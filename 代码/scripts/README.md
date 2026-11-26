# 开发与质量检查脚本

本目录存放 Lectio 的提交前质量门禁脚本及若干界面辅助工具。所有脚本均基于 Python 标准库，运行前请切换到 `代码/` 目录。

## 核心门禁脚本

### `check.py` —— 提交前一键检查

本机开发与 CI 复用的统一入口，任一步失败即返回非零退出码：

```powershell
cd 代码

# 全量检查：密钥扫描 + 后端单元测试 + 前端类型检查与构建
python scripts/check.py

# 仅运行密钥扫描 + 后端单元测试（未改动前端时提速）
python scripts/check.py --skip-frontend
```

依次执行三项检查：
1. **密钥扫描**：扫描所有 `git ls-files` 跟踪的文本文件，拦截疑似 API Key（`sk-...`）、私钥块及 GitHub Token，避免误提交敏感凭证；
2. **后端离线测试**：在强制 UTF-8 环境下运行 `python -m unittest discover -s backend/tests -t backend/tests`（1,235 项，不联网、不消耗模型额度）；
3. **前端类型检查与构建**：在 `frontend/` 执行 `vue-tsc -b && vite build`。

## 辅助开发工具

以下脚本为界面调研与早期静态原型制作阶段留存的独立工具，不影响主程序运行与打包：

| 脚本 | 用途 |
| --- | --- |
| `shot_web.py` | 调用本机无头 Chrome 对指定网页截图（无需额外浏览器驱动），用于收集界面排版参考 |
| `build_frontend_prototype.py` | 将真实章节产物内嵌为单文件 HTML 原型 |
| `build_prototype_variants.py` | 生成多套信息组织方案的静态原型对比页 |
| `check_prototype.py` | 校验静态原型 HTML 的标签闭合、JS 语法与占位符残留 |
| `shot_prototype.py` | 使用系统 Edge 无头模式对静态原型批量截图 |

## 编写约定

- 路径统一相对脚本位置推导仓库根目录，不硬编码个人本机绝对路径；
- 质量门禁类脚本保持零第三方依赖，确保在任意标准 Python ≥ 3.11 环境中可直接运行；
- 临时输出默认写入仓库根目录下的 `output/` 或 `.work/`（均已纳入 `.gitignore`）。

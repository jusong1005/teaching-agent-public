# Lectio 官网下载页（静态部署与 Gitea 接入指南）

本目录是 **Lectio** 的独立产品官网与客户端下载页，采用纯静态 HTML / CSS / JS 编写，**零外部 CDN 依赖、零构建步骤**，上传到任意静态服务器（Nginx / Caddy / Docker / Apache）即可直接运行。

## 目录结构

```text
website/
├── index.html                 官网下载页主文档（语义化结构 + 键盘无障碍）
├── styles.css                 设计变量与样式（复用 Lectio 深浅双主题）
├── config.js                  下载源配置（重点：配置 Gitea 地址与备用源）
├── app.js                     系统识别、Gitea/GitHub 版本同步与交互逻辑
├── assets/
│   ├── logo.png               品牌图标
│   └── favicon.png            站点 Favicon
└── deploy/
    ├── nginx.conf             Nginx 生产配置（含 Gitea API 反代模板）
    └── docker-compose.yml     一键 Docker 启动配置
```

---

## 一、本地预览

在仓库根目录执行任一静态服务器命令即可在浏览器打开验收：

```powershell
python -m http.server 8088 --directory website
```

然后浏览器访问 `http://127.0.0.1:8088`。

---

## 二、把安装包放到 Gitea 并接入本下载页

### 第 1 步：在 Gitea 创建公开仓库并发布 Release

1. 在你的 Gitea 实例（例如 `https://git.your-school.edu.cn`）新建公开仓库（例如 `jusong1005/lectio`）。
2. 进入仓库的 **发行版（Releases） → 发布新版**，填写标签如 `v0.3.12`，并将安装包上传为附件：
   - Windows 64 位：`Lectio_0.3.12_x64-setup.exe`
   - macOS Apple Silicon：`Lectio_0.3.12_aarch64.pkg`（推荐）、`Lectio_0.3.12_aarch64.dmg`
   - macOS Intel：`Lectio_0.3.12_x64.pkg`（推荐）、`Lectio_0.3.12_x64.dmg`

> 附件按上述标准命名（与桌面端打包脚本产物名完全一致）即可被网页自动识别并匹配到对应平台卡片与精确文件大小。

### 第 2 步：修改 `website/config.js`

打开 `website/config.js`，填好 `gitea` 区块中的 3 个字段即可：

```js
gitea: {
  enabled: true,
  label: 'Gitea 节点',
  baseUrl: 'https://git.your-school.edu.cn', // 改成你的 Gitea 地址（末尾不加 /）
  apiBaseUrl: '',                             // 若配置了下方 Nginx 反代，填 '/gitea-api'
  owner: 'jusong1005',                        // 改成你的 Gitea 用户名或组织名
  repo: 'lectio',                             // 改成你的 Gitea 仓库名
  releasesPageUrl: '',
},
```

- **留空 `gitea.baseUrl` 时**：页面会自动使用备用 GitHub Releases（国内镜像加速 + GitHub 直连），开箱即可预览和测试。
- **填写 `gitea.baseUrl` 后**：`Gitea 节点` 会自动成为默认首选源，页面每次打开都会调用 `{apiBaseUrl}/api/v1/repos/{owner}/{repo}/releases/latest` 自动获取最新版本号、精确文件大小与更新日志。
- **纯校内 / 内网环境**：如不希望页面出现 GitHub 线路，将 `config.js` 中 `github.enabled` 改为 `false` 即可，页面会自动收起线路切换器并只保留 Gitea 单一来源。

### 第 3 步：处理 Gitea 跨域（可选，强烈推荐）

点击下载按钮属于普通文件跳转，**永远不会受 CORS 跨域限制**；但实时拉取最新版本号与精确文件大小需要前端请求 Gitea 的 JSON API。以下两种方式任选其一即可畅通：

- **方式 A（推荐，同源反代）**：在服务器 Nginx 配置中取消注释 `website/deploy/nginx.conf` 里的 `location ^~ /gitea-api/` 块，并把 `config.js` 的 `gitea.apiBaseUrl` 设为 `'/gitea-api'`。
- **方式 B（在 Gitea 端开启 CORS）**：编辑 Gitea 配置文件 `app.ini`：
  ```ini
  [cors]
  ENABLED = true
  ALLOW_DOMAIN = lectio.your-school.edu.cn
  METHODS = GET,HEAD,OPTIONS
  ```

---

## 三、部署到服务器

### 方式 1：直接部署到 Nginx

```bash
# 1. 上传 website/ 目录到服务器
scp -r website/ root@your-server:/var/www/lectio-website

# 2. 复制并按需编辑 Nginx 配置（修改 server_name 与可选的 Gitea 反代）
sudo cp /var/www/lectio-website/deploy/nginx.conf /etc/nginx/conf.d/lectio-download.conf
sudo nginx -t && sudo systemctl reload nginx
```

### 方式 2：Docker Compose 启动

将 `website/` 上传至服务器后，在 `website/deploy/` 目录执行：

```bash
docker compose up -d
```

默认监听 `8080` 端口，可在前方套 Caddy / Nginx 自动签发 HTTPS 证书。

---

## 四、后续发版维护

- 接入 Gitea API（或 GitHub API）后，每次在 Gitea 发布新 Release（如 `v0.3.13`）并上传对应安装包，**下载页会自动同步最新版本号、文件体积、下载直链与顶部更新记录，无需改页面代码**。
- 为保证弱网或 API 不可达时仍有准确兜底，建议大版本发布后顺手把 `config.js` 里的 `fallback.version` 与 `changelog` 更新为最新版。

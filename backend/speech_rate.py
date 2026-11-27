"""用真实音频校准口播语速（命令行入口）。

    python -m backend.speech_rate                       # 量 output/ 下所有课
    python -m backend.speech_rate --course "样例-第1章渲染图"
    python -m backend.speech_rate --json                # 出 JSON，给脚本用

不调模型、不联网、不改任何文件：只读 `audio/*.mp3` 的头 + `讲稿/*.md`。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from lectio import paths, speech_rate  # noqa: E402

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:
        pass


def _print(report: speech_rate.SpeechRateReport) -> None:
    print(f"\n=== {report.course} ===")
    if report.verdict == "no-audio":
        for note in report.notes:
            print(f"  {note}")
        return
    print(
        f"  {report.pages} 页有音频 · 共 {report.total_chars:,} 字 · "
        f"音频 {report.total_audio_seconds / 60:.1f} 分钟（其中停顿 {report.total_pause_seconds:.0f} 秒）"
    )
    print(f"  实测语速（原始）    {report.raw_rate:6.1f} 字/分钟")
    print(f"  实测语速（扣停顿）  {report.effective_rate:6.1f} 字/分钟  ← 这个才是该拿去当标准的")
    print(f"  产物声明值          {report.declared_rate if report.declared_rate is not None else '（没有）'}")
    print(f"  现行标准值          {report.standard_rate:.0f} 字/分钟")
    print(f"  判定                {report.verdict}")
    for note in report.notes:
        print(f"  ⚠️ {note}")
    if report.sources:
        print(f"  时长来源            {report.sources}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="用真实 mp3 时长校准口播语速（只读，不改文件）")
    parser.add_argument("--course", default="", help="只量某一门（目录名）")
    parser.add_argument("--out", default="", help="产物根目录，默认仓库根的 output/")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    out_root = paths.resolve_output(args.out) if args.out else paths.DEFAULT_OUT_DIR
    if args.course:
        reports = [speech_rate.calibrate(out_root / args.course)]
    else:
        reports = speech_rate.calibrate_all(out_root)

    if not reports:
        print(f"{out_root} 下没有可量的课")
        return 1

    if args.json:
        print(json.dumps([r.as_dict() for r in reports], ensure_ascii=False, indent=2))
    else:
        for report in reports:
            _print(report)

        measured = [r.effective_rate for r in reports if r.pages]
        if measured:
            print(
                f"\n小结：{len(measured)} 门可量，实测 {min(measured):.1f}–{max(measured):.1f} 字/分钟；"
                f"现行标准值 {speech_rate.STANDARD_CHARS_PER_MIN:.0f}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

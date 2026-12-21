"""命令行入口：python -m hengke.main [参数]

常用：
    python -m hengke.main                  # 正常出报告并投递（配置里启用的渠道）
    python -m hengke.main --no-deliver     # 只生成，不发信（调试用）
    python -m hengke.main --refresh        # 强制重新下载行情
    python -m hengke.main --symbols hstech,chinext
    python -m hengke.main --open           # 生成后直接打开网页版
"""

from __future__ import annotations

import argparse
import sys

from . import constants
from .controllers import delivery_controller, report_controller
from .utils import setup_logging
from .views import console_view


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="hengke-tracker", description="恒生科技等指数的每日跟踪日报生成器"
    )
    parser.add_argument(
        "--symbols",
        default=constants.CORE_INSTRUMENT_KEY,
        help=f"要生成报告的标的 key，逗号分隔（可选：{', '.join(i['key'] for i in constants.WATCHLIST)}）",
    )
    parser.add_argument("--refresh", action="store_true", help="忽略缓存，强制重新下载行情")
    parser.add_argument("--no-deliver", action="store_true", help="只生成报告，不发邮件/微信")
    parser.add_argument("--open", action="store_true", help="生成后打开网页版报告")
    parser.add_argument("--verbose", action="store_true", help="输出更详细的日志")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    # Windows 控制台默认 GBK，中文+符号容易乱码，这里统一切到 UTF-8
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:                       # noqa: BLE001
        pass

    args = parse_args(argv)
    logger = setup_logging(args.verbose)
    settings = report_controller.load_settings()
    symbols = [item.strip() for item in args.symbols.split(",") if item.strip()]

    exit_code = 0
    for symbol in symbols:
        try:
            report, meta = report_controller.build_report(
                symbol, settings, force_refresh=args.refresh
            )
            paths = report_controller.render_outputs(report)
            console_view.print_summary(report)
            print(f"数据来源：{meta.get('source')}（缓存命中：{meta.get('from_cache')}）")
            print(f"网页版：{paths['html']}")
            print(f"PDF 版：{paths['pdf']}")

            if not args.no_deliver:
                for line in delivery_controller.deliver(
                    report, settings, html_path=paths["html"], pdf_path=paths["pdf"]
                ):
                    print(line)

            if args.open:
                import webbrowser

                webbrowser.open(paths["latest_html"].as_uri())
        except Exception as exc:            # noqa: BLE001 - 单个标的失败不影响其它标的
            logger.exception("生成 %s 报告失败：%s", symbol, exc)
            exit_code = 1

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())

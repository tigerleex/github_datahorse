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

from . import config, constants
from .controllers import delivery_controller, report_controller
from .services import data_provider
from .utils import setup_logging
from .views import console_view

# 退出码严重度：数值越大越严重（多标的循环时取最大的那个）
# 4 = 配置不可用（main 里直接返回，不参与多标的比较）
SEVERITY = {0: 0, 1: 1, 2: 2, 3: 3, 4: 4}


def _worse(current: int, candidate: int) -> int:
    """返回两者中更严重的退出码。"""
    return candidate if SEVERITY.get(candidate, 1) > SEVERITY.get(current, 0) else current


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="hengke-tracker", description="恒生科技等指数的每日跟踪日报生成器"
    )
    parser.add_argument(
        "--symbols",
        default=None,
        help=(
            "要生成报告的标的 key，逗号分隔（默认取 config/settings.json 的 portfolio.instrument；"
            f"可选：{', '.join(i['key'] for i in constants.WATCHLIST)}）"
        ),
    )
    parser.add_argument("--refresh", action="store_true", help="忽略缓存，强制重新下载行情")
    parser.add_argument("--no-deliver", action="store_true", help="只生成报告，不发邮件/微信")
    parser.add_argument(
        "--force-deliver",
        action="store_true",
        help="同一交易日已投递过也再发一次（默认按报告日期去重，节假日不会重复推送）",
    )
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

    # 配置错误是"环境问题"，不是"程序 bug"：给一句人话 + 稳定退出码，
    # 不要甩一整屏 traceback（定时任务日志里没人愿意读栈）。
    try:
        settings = report_controller.load_settings()
    except config.ConfigError as exc:
        logger.error("配置不可用：%s", exc)
        print(f"配置不可用：{exc}")
        print("提示：检查 config/settings.json 的 JSON 语法与字段名；示例见 config/settings.example.json")
        return 4

    # 默认标的来自配置（portfolio.instrument），CLI 显式传 --symbols 时以 CLI 为准。
    # 旧版这里写死 constants.CORE_INSTRUMENT_KEY，配置里的 instrument 校验了却永远不生效。
    default_symbol = config.portfolio_options(settings).instrument
    symbols = [
        item.strip() for item in (args.symbols or default_symbol).split(",") if item.strip()
    ]

    # 多标的时退出码取"最严重"的那个：旧版被最后一次赋值覆盖，BLOCK 报错可能被后面的成功盖掉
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
                allowed, reason = delivery_controller.should_deliver(
                    report, force=args.force_deliver
                )
                if not allowed:
                    logger.info("跳过投递：%s", reason)
                    print("跳过投递：" + reason)
                else:
                    for line in delivery_controller.deliver(
                        report, settings, html_path=paths["html"], pdf_path=paths["pdf"]
                    ):
                        print(line)

            if args.open:
                import webbrowser

                webbrowser.open(paths["latest_html"].as_uri())

        except report_controller.QualityBlockedError as exc:
            # 数据不可信时不产出"建议"，只留一份异常说明并告警
            notice = report_controller.write_block_notice(exc.instrument, exc.issues)
            logger.error("数据体检阻断：%s（说明：%s）", "；".join(exc.issues), notice)
            if not args.no_deliver:
                for line in delivery_controller.deliver_alert(
                    settings,
                    title=f"【{exc.instrument.name}】数据异常，今日不出建议",
                    message="\n".join(f"- {item}" for item in exc.issues),
                ):
                    print(line)
            exit_code = _worse(exit_code, 2)

        except data_provider.DataUnavailableError as exc:
            logger.error("取数失败：%s", exc)
            if not args.no_deliver:
                for line in delivery_controller.deliver_alert(
                    settings,
                    title=f"【{symbol}】取数失败，今日报告未生成",
                    message=str(exc),
                ):
                    print(line)
            exit_code = _worse(exit_code, 3)

        except Exception as exc:            # noqa: BLE001 - 单个标的失败不影响其它标的
            logger.exception("生成 %s 报告失败：%s", symbol, exc)
            exit_code = _worse(exit_code, 1)

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())

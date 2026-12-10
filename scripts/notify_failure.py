"""GitHub Actions の更新が失敗したときに、メールで知らせる（2026-12-10〜）。

ワークフローの最後に「失敗したときだけ」動く手順から呼ぶ。使うのは Python の標準の部品と notify.py だけ。
引数: 何の更新か（例: 毎朝のレポート）。実行のURLは GitHub が入れる環境変数から作る。
"""

import os
import sys

from notify import _REPORT_URL, send_plain_email


def build_message(what: str, env: dict) -> tuple[str, str]:
    run_url = ""
    if env.get("GITHUB_SERVER_URL") and env.get("GITHUB_REPOSITORY") and env.get("GITHUB_RUN_ID"):
        run_url = f"{env['GITHUB_SERVER_URL']}/{env['GITHUB_REPOSITORY']}/actions/runs/{env['GITHUB_RUN_ID']}"
    body = "\n".join([
        f"{what}の更新が途中で失敗しました。",
        "ページは前回の更新のままか、一部だけ新しくなっています。",
        "",
        f"失敗した実行の記録: {run_url}" if run_url else "失敗した実行の記録: GitHub の Actions の画面を見てください",
        f"レポート: {_REPORT_URL}",
        "",
        "次の自動更新で直ることも多いですが、続くようならこのメールの内容を知らせてください。",
    ])
    return f"【投資ダッシュボード】{what}の更新が失敗しました", body


if __name__ == "__main__":
    send_plain_email(*build_message(sys.argv[1] if len(sys.argv) > 1 else "ダッシュボード", dict(os.environ)))

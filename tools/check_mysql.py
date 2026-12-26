"""Run migrations and tests on a disposable MySQL, never on the project DB."""

import argparse
import os
import secrets
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def check(port: int, *, live_ranks: list[int] | None = None) -> None:
    if port == 3306 or not 1024 <= port <= 65535:
        raise ValueError("Choose a dedicated test port")
    env = os.environ.copy()
    password = secrets.token_hex(32)
    env.update(
        COMMON_TEST_PASSWORD=password,
        COMMON_TEST_PORT=str(port),
        DB_HOST="127.0.0.1",
        DB_NAME="common_test",
        DB_USER="common_test",
        DB_PORT=str(port),
        DB_PASSWORD=password,
        ENVIRONMENT="test",
    )
    compose = [
        "docker",
        "compose",
        "--env-file",
        ".env.example",
        "-p",
        "qa-" + secrets.token_hex(6),
        "-f",
        "compose.test.yml",
    ]
    alembic = ["uv", "run", "--locked", "alembic", "-c", "backend/alembic.ini"]

    def run(cmd: list[str]) -> None:
        subprocess.run(cmd, cwd=ROOT, env=env, check=True)

    try:
        run([*compose, "up", "-d", "--wait", "--wait-timeout", "150"])
        run([*alembic, "upgrade", "001_users_audit"])
        run([*alembic, "upgrade", "e2bfbaf7bfd5"])
        run([*alembic, "upgrade", "head"])
        run([*alembic, "check"])
        if live_ranks:
            run(
                [
                    "uv",
                    "run",
                    "--locked",
                    "python",
                    "-m",
                    "tools.live_generation",
                    *map(str, live_ranks),
                ]
            )
            return
        # Exercise the QuizFactory revision in both directions before tests.
        run([*alembic, "downgrade", "e2bfbaf7bfd5"])
        tables = subprocess.check_output(
            [
                *compose,
                "exec",
                "-T",
                "db-test",
                "sh",
                "-c",
                'MYSQL_PWD="$MYSQL_PASSWORD" mysql -h127.0.0.1 -ucommon_test '
                'common_test -N -e "SHOW TABLES"',
            ],
            cwd=ROOT,
            env=env,
            text=True,
        ).split()
        if set(tables) != {
            "alembic_version",
            "users",
            "audit_log",
            "auth_grants",
            "login_windows",
        }:
            raise RuntimeError(f"Unexpected tables after downgrade: {tables}")
        run([*alembic, "upgrade", "head"])
        run([*alembic, "check"])
        run(
            [
                "uv",
                "run",
                "--locked",
                "pytest",
                "-q",
                "--cov=backend.app",
                "--cov-fail-under=80",
                "--tb=short",
            ]
        )
    finally:
        run([*compose, "down", "--volumes"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=33617)
    parser.add_argument("--live-ranks", nargs="+", type=int)
    args = parser.parse_args()
    check(args.port, live_ranks=args.live_ranks)

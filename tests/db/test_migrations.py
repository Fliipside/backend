from pathlib import Path

from alembic.script import ScriptDirectory


def test_migrations_have_single_head():
    # head가 둘 이상이면 배포의 `alembic upgrade head`가 실패한다.
    migrations = Path(__file__).parents[2] / "migrations"
    assert len(ScriptDirectory(str(migrations)).get_heads()) == 1

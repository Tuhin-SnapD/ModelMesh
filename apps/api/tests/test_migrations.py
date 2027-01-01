"""Tests for Alembic baseline migration integrity and offline SQL workflows."""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

API_DIR = Path(__file__).resolve().parents[1]
ALEMBIC_INI = API_DIR / "alembic.ini"


def test_alembic_single_baseline_revision() -> None:
    cfg = Config(str(ALEMBIC_INI))
    script = ScriptDirectory.from_config(cfg)

    heads = script.get_heads()
    bases = script.get_bases()
    revisions = list(script.walk_revisions())

    assert heads == ["20270101_0003"]
    assert bases == ["20261215_0001"]
    assert len(revisions) == 3


def test_alembic_offline_upgrade_and_downgrade_sql(
    capsys: pytest.CaptureFixture[str],
) -> None:
    upgrade_cfg = Config(str(ALEMBIC_INI))
    command.upgrade(upgrade_cfg, "head", sql=True)
    upgrade_sql = capsys.readouterr().out
    assert "alembic_version" in upgrade_sql
    assert "20261225_0002" in upgrade_sql
    assert "20270101_0003" in upgrade_sql
    assert "CREATE TABLE organizations" in upgrade_sql
    assert "CREATE TABLE usage_ledger" in upgrade_sql
    assert "CREATE TABLE guardrail_policies" in upgrade_sql
    assert "CREATE TABLE webhook_deliveries" in upgrade_sql

    downgrade_cfg = Config(str(ALEMBIC_INI))
    command.downgrade(downgrade_cfg, "20270101_0003:base", sql=True)
    downgrade_sql = capsys.readouterr().out
    assert "DROP TABLE webhook_deliveries" in downgrade_sql
    assert "DROP TABLE guardrail_policies" in downgrade_sql
    assert "DROP TABLE usage_ledger" in downgrade_sql
    assert "DROP TABLE organizations" in downgrade_sql

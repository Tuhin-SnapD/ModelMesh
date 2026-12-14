"""Tests for SQLAlchemy Base and PostgreSQL naming conventions."""

from sqlalchemy import ForeignKey, Integer, MetaData, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from modelmesh_common.db import NAMING_CONVENTION, Base


def test_naming_convention_keys() -> None:
    assert set(NAMING_CONVENTION.keys()) == {"ix", "uq", "ck", "fk", "pk"}


def test_base_applies_naming_conventions() -> None:
    test_metadata = MetaData(naming_convention=NAMING_CONVENTION)

    class Parent(Base):
        __tablename__ = "test_parent"
        metadata = test_metadata
        id: Mapped[int] = mapped_column(Integer, primary_key=True)
        code: Mapped[str] = mapped_column(String(32), index=True)

        __table_args__ = (UniqueConstraint("code"),)

    class Child(Base):
        __tablename__ = "test_child"
        metadata = test_metadata
        id: Mapped[int] = mapped_column(Integer, primary_key=True)
        parent_id: Mapped[int] = mapped_column(ForeignKey("test_parent.id"))

    parent_table = Parent.__table__
    child_table = Child.__table__

    assert parent_table.primary_key.name == "pk_test_parent"
    assert any(c.name == "uq_test_parent_code" for c in parent_table.constraints)
    assert any(ix.name == "ix_test_parent_code" for ix in parent_table.indexes)
    assert any(
        fk.name == "fk_test_child_parent_id_test_parent"
        for fk in child_table.foreign_key_constraints
    )

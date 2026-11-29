from pathlib import Path

import pytest

from model_routing.paths import resolve_under


@pytest.fixture
def base(tmp_path: Path) -> Path:
    (tmp_path / "base" / "run").mkdir(parents=True)
    (tmp_path / "base-sibling").mkdir()
    return (tmp_path / "base").resolve()


@pytest.mark.parametrize("raw", ["run", "missing/child", "run/../run"])
def test_paths_inside_base_are_resolved(base: Path, raw: str) -> None:
    assert Path(resolve_under(base, raw)) == (base / raw).resolve()


@pytest.mark.parametrize("raw", [".", "run/.."])
def test_base_itself_is_allowed(base: Path, raw: str) -> None:
    assert resolve_under(base, raw) == str(base)


@pytest.mark.parametrize("raw", ["..", "../base-sibling", "run/../../x", "/etc"])
def test_paths_outside_base_are_rejected(base: Path, raw: str) -> None:
    with pytest.raises(ValueError):
        resolve_under(base, raw)


def test_symlink_out_of_base_is_rejected(base: Path) -> None:
    (base / "link").symlink_to(base.parent / "base-sibling")
    with pytest.raises(ValueError):
        resolve_under(base, "link")

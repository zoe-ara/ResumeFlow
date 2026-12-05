from pathlib import Path

from app.files import route_file, safe_component, sha256_file


def test_safe_component_blocks_traversal():
    value = safe_component("../../مالی\\گزارش")
    assert "/" not in value and "\\" not in value and ".." not in value


def test_route_and_hash(tmp_path: Path):
    source = tmp_path / "input.pdf"
    source.write_bytes(b"resume")
    digest = sha256_file(source)
    target = route_file(source, tmp_path / "out", "مالی", "علی/رضا", digest)
    assert target.exists()
    assert target.parent.name == "مالی"
    assert target.name.endswith(".pdf")

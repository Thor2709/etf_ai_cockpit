from __future__ import annotations

from etf_cockpit.app.pages.release_readiness import release_readiness_page
from etf_cockpit.app.pages import release_readiness
from etf_cockpit.app.state import AppState
from etf_cockpit.application.snapshot_builder import build_snapshot


def _walk(control):
    yield control
    for child in getattr(control, "controls", []) or []:
        yield from _walk(child)
    content = getattr(control, "content", None)
    if content is not None:
        yield from _walk(content)
    body = getattr(control, "body", None)
    if body is not None:
        yield from _walk(body)


def _text(control) -> str:
    chrome = getattr(control, "chrome", None)
    header = [getattr(chrome, "title", ""), getattr(chrome, "subtitle", "")]
    return "\n".join([*header, *(str(getattr(item, "value", "") or getattr(item, "text", "")) for item in _walk(control))])


def test_release_readiness_shows_fail_closed_certification_evidence() -> None:
    snapshot = build_snapshot()
    state = AppState(snapshot=snapshot, selected_etf=snapshot.config.ui.default_etf)

    text = _text(release_readiness_page(None, state))

    assert "Release Readiness" in text
    assert "ISSUE-0152" in text
    assert "blocked" in text.casefold()
    assert "execution_allowed=false" in text
    assert "Legal terms" in text
    assert "Accepted limitations" in text
    assert "Quality programme" in text
    assert "ISSUE-0143" in text
    assert "Markdown:" in text


def test_release_readiness_fails_closed_for_non_object_status_root(tmp_path, monkeypatch) -> None:
    status = tmp_path / "docs" / "product-completion"
    status.mkdir(parents=True)
    (status / "CURRENT_STATUS.json").write_text("[]", encoding="utf-8")
    monkeypatch.setattr(release_readiness, "ROOT", tmp_path)
    monkeypatch.setattr(release_readiness, "CODE_CONFIG_DIR", tmp_path / "configs")
    snapshot = build_snapshot()
    state = AppState(snapshot=snapshot, selected_etf=snapshot.config.ui.default_etf)
    assert "Readiness projection unavailable; activation remains blocked." in _text(
        release_readiness_page(None, state)
    )


def test_release_readiness_uses_code_programme_evidence_with_a_separate_data_root(tmp_path, monkeypatch) -> None:
    snapshot = build_snapshot()
    state = AppState(snapshot=snapshot, selected_etf=snapshot.config.ui.default_etf)
    monkeypatch.setattr(release_readiness, "ROOT", tmp_path)
    text = _text(release_readiness_page(None, state))
    assert "canonical records loaded" in text
    assert "Readiness projection unavailable" not in text
    assert "signed ISSUE-0152 release manifest evidence is not present" in text
    assert "execution_allowed=false" in text

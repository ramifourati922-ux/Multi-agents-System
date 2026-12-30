"""The Streamlit pages, driven without a browser."""

import time

import pytest
from streamlit.testing.v1 import AppTest

import ui.worker
from agents.runner import Runner
from tests.world import make_context


@pytest.fixture
def app(settings, monkeypatch):
    import streamlit as st

    st.cache_resource.clear()
    monkeypatch.setattr("settings.get_settings", lambda: settings)
    monkeypatch.setattr(
        ui.worker, "Runner", lambda s: Runner(s, lambda x, run, budget: make_context(x, budget))
    )
    return AppTest.from_file("../ui/app.py", default_timeout=30)


def wait(app, condition):
    for _ in range(100):
        app.run()
        assert not app.exception, app.exception
        if condition(app):
            return
        time.sleep(0.2)
    raise AssertionError("The page did not change in time")


def test_from_topic_to_report(app):
    app.run()
    app.text_input[0].input("Livraison de repas à Sfax")
    app.button[0].click()
    wait(app, lambda a: any(b.label == "Approve and start" for b in a.button))
    next(b for b in app.button if b.label == "Approve and start").click()
    wait(app, lambda a: a.tabs)
    text = " ".join(m.value for m in app.markdown)
    assert "12,5 millions" in text
    assert 'id="src-1"' in text
    app.query_params.clear()
    app.sidebar.radio[0].set_value("History").run()
    assert app.dataframe[0].value["Status"].tolist() == ["Done"]


def test_empty_topic_is_refused(app):
    app.run()
    app.button[0].click().run()
    assert app.error[0].value == "Enter a market to study."

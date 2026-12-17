from app.services.poller import run_check


def test_check():
    assert run_check()

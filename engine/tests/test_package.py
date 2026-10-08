import nsched_engine


def test_package_exposes_version() -> None:
    assert nsched_engine.__version__ == "0.1.0"

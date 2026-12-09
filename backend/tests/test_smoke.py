import faren
from faren.errors import ModelCorrectableError


def test_package_exposes_version_and_base_error() -> None:
    assert faren.__version__ == "0.1.0"
    assert issubclass(ModelCorrectableError, Exception)

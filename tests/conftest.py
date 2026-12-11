import pytest

from hwassist.fixture_runner import FixtureRunner


@pytest.fixture
def laptop():
    return FixtureRunner("laptop")


@pytest.fixture
def soldered():
    return FixtureRunner("soldered")


@pytest.fixture
def locked():
    return FixtureRunner("locked_down")


def fx(profile, key):
    return FixtureRunner(profile).run(key).stdout

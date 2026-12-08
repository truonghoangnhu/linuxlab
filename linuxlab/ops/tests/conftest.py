import pytest

from linuxlab.sync.tests.conftest import (  # noqa: F401 -- fixture re-export
    build_quiz_world,
    keypair,
)

from ._world import NODE_SETTINGS, install_quiz


@pytest.fixture
def node(settings, keypair):  # noqa: F811
    """This process is a sync-enabled Node with one active quiz package."""
    for name, value in NODE_SETTINGS.items():
        setattr(settings, name, value)
    world = build_quiz_world()
    install_quiz(world, keypair)
    return world

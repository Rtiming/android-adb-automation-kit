"""Shared offline test helpers."""
import os

# Variables a platform needs to locate the home directory (Path.home on Windows).
HOME_VARS = ('HOME', 'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH', 'SYSTEMROOT')


def bare_env(**extra):
    """A minimal environment for ``mock.patch.dict(os.environ, bare_env(), clear=True)``."""
    env = {key: os.environ[key] for key in HOME_VARS if key in os.environ}
    env.update(extra)
    return env

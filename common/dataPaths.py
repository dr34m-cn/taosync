"""Runtime data directory helpers supporting optional TAO_DATA_DIR overrides."""
import os
from pathlib import Path

DEFAULT_DATA_DIR = 'DEFAULT'


def is_default_data_dir(env=None):
    env_map = os.environ if env is None else env
    raw = (env_map.get('TAO_DATA_DIR') or '').strip()
    return not raw or raw.upper() == DEFAULT_DATA_DIR


def data_dir(env=None):
    """Return the active TaoSync data directory.

    When TAO_DATA_DIR is unset, empty, or 'DEFAULT' (case-insensitive), this
    returns the relative Path('data') so standard deployments keep using the
    current working / program directory's `data/` folder unchanged.
    """
    env_map = os.environ if env is None else env
    raw = (env_map.get('TAO_DATA_DIR') or '').strip()
    if not raw or raw.upper() == DEFAULT_DATA_DIR:
        return Path('data')
    return Path(os.path.expanduser(raw)).resolve()


def data_path(*parts, env=None):
    return data_dir(env=env).joinpath(*parts)

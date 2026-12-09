"""Locate installed local Python interpreters for WindPy without scanning data folders."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import stat
import sys


REPO = Path(__file__).resolve().parents[1]


def local_path(value):
    if not value:
        return None
    try:
        path = Path(value)
        if not path.is_absolute() or '..' in path.parts:
            return None
        if os.name == 'nt':
            from ctypes import windll

            if not path.drive or len(path.drive) != 2 or path.drive.upper() == 'Z:':
                return None
            if windll.kernel32.GetDriveTypeW(str(path.anchor)) not in (2, 3, 6):
                return None
        for part in (*reversed(path.parents), path):
            data = part.lstat()
            if stat.S_ISLNK(data.st_mode) or getattr(data, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                return None
        return path
    except (OSError, TypeError, ValueError):
        return None


def python_path(value):
    if not value:
        return None
    try:
        path = Path(str(value).strip().strip('"'))
        if path.name.lower() == 'pythonw.exe':
            path = path.with_name('python.exe')
        if os.name == 'nt' and path.name.lower() != 'python.exe':
            return None
        path = local_path(path)
        return path if path and path.is_file() else None
    except (OSError, ValueError):
        return None


def inherited_python(config):
    selected = config.get('overview_wind_python') or config.get('wind_python')
    if selected:
        return python_path(selected)
    for relative in ('index_futures_basis/config.local.json', 'securities_lending/config.local.json'):
        path = local_path(REPO / relative)
        if path:
            try:
                value = json.loads(path.read_text(encoding='utf-8-sig'))
                candidate = python_path(value.get('wind_python')) if isinstance(value, dict) else None
                if candidate:
                    return candidate
            except (OSError, ValueError):
                pass
    return python_path(sys.executable)


def wind_config(paths):
    custom = os.environ.get('SWHY_DASHBOARD_LOCAL_ROOT')
    root = paths.repo_root / 'dashboard' / 'localsetting'
    profiles = [Path(custom)] if custom else [root / 'app', root / 'numeric_excel', root]
    for profile in profiles:
        native = local_path(profile / 'native.json')
        if native:
            try:
                values = json.loads(native.read_text(encoding='utf-8-sig'))
                if isinstance(values, dict):
                    return {key: values[key] for key in ('overview_wind_python', 'wind_python') if key in values}
            except (OSError, ValueError):
                pass
    return {}


def registered_python():
    if os.name != 'nt':
        return
    import winreg

    def children(key):
        return (winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0]))

    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            access = winreg.KEY_READ | view
            try:
                with winreg.OpenKey(hive, r'Software\Python', 0, access) as root:
                    for company in children(root):
                        with winreg.OpenKey(root, company, 0, access) as entries:
                            for tag in children(entries):
                                try:
                                    with winreg.OpenKey(entries, tag + r'\InstallPath', 0, access) as key:
                                        try:
                                            yield winreg.QueryValueEx(key, 'ExecutablePath')[0]
                                        except OSError:
                                            directory = winreg.QueryValueEx(key, '')[0]
                                            yield Path(directory) / 'python.exe'
                                except (OSError, TypeError):
                                    continue
            except OSError:
                continue


def candidates(config, saved=None):
    name = 'python.exe' if os.name == 'nt' else 'python3'
    yield saved
    yield inherited_python(config)
    yield sys.executable
    yield from registered_python()
    for key in ('VIRTUAL_ENV', 'CONDA_PREFIX'):
        if os.environ.get(key):
            root = Path(os.environ[key])
            yield root / name
            yield root / ('Scripts' if os.name == 'nt' else 'bin') / name
    for directory in os.environ.get('PATH', '').split(os.pathsep):
        if directory:
            yield Path(directory.strip('"')) / name
    roots = []
    conda = os.environ.get('CONDA_EXE')
    if conda and Path(conda).is_absolute():
        roots.append(Path(conda).parent.parent)
    prefix = Path(os.environ.get('CONDA_PREFIX') or sys.prefix)
    if local_path(prefix / 'conda-meta'):
        roots.append(prefix)
        if prefix.parent.name.lower() == 'envs':
            roots.append(prefix.parent.parent)
    for key in ('LOCALAPPDATA', 'PROGRAMDATA', 'PROGRAMFILES', 'USERPROFILE'):
        if os.environ.get(key):
            parent = Path(os.environ[key])
            roots.extend(parent / name for name in ('Miniconda3', 'Anaconda3', 'Miniforge3', '.conda'))
    for root in dict.fromkeys(roots):
        yield root / name
        envs = local_path(root / 'envs')
        if envs:
            try:
                yield from (child / name for child in sorted(envs.iterdir()))
            except OSError:
                pass


def discover_python(config, saved, probe):
    paths = {}
    for value in candidates(config, saved):
        path = python_path(value)
        if path:
            paths.setdefault(os.path.normcase(str(path)), path)
    with ThreadPoolExecutor(max_workers=4) as executor:
        available = executor.map(probe, paths.values())
        return [str(path) for path, usable in zip(paths.values(), available) if usable]

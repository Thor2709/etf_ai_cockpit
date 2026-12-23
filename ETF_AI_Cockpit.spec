# -*- mode: python ; coding: utf-8 -*-

from importlib.util import find_spec
from pathlib import Path
import sys
from PyInstaller.utils.hooks import collect_data_files


def package_directory(name):
    origin = find_spec(name).origin
    if not origin or origin == 'built-in':
        raise RuntimeError(f'Could not locate package {name!r} for packaging.')
    return Path(origin).resolve().parent


# The compiled kernels are the one production path of their calculations: a build without them fails here.
if find_spec('etf_kernels') is None:
    raise RuntimeError('The etf_kernels extension is not installed (python -m pip install ./rust/etf_kernels).')
flet_web_directory = package_directory('flet_web')
flet_directory = package_directory('flet')
# PyInstaller executes spec files in a namespace without ``__file__`` on
# current Python/PyInstaller combinations.  SPECPATH is supplied by the
# builder; the cwd fallback keeps direct spec evaluation deterministic.
spec_root = Path(globals().get('SPECPATH', Path.cwd())).resolve()
sys.path.insert(0, str(spec_root / 'src'))
version_file = spec_root / 'packaging' / 'windows_version_info.txt'
programme_data = [
    (str(spec_root / 'issues' / 'issue_registry.json'), 'issues'),
    (str(spec_root / 'docs' / 'product-completion' / 'CURRENT_STATUS.json'), 'docs/product-completion'),
]
runtime_binaries = []
for package_name in ('numpy', 'scipy', 'pandas', 'pyarrow'):
    directory = package_directory(package_name).parent / f'{package_name}.libs'
    runtime_binaries.extend((str(path), '.') for path in directory.glob('*.dll'))


a = Analysis(
    ['src\\etf_cockpit\\main.py'],
    pathex=['src', str(flet_web_directory.parent)],
    binaries=runtime_binaries,
    datas=[('configs', 'configs'), ('models/lightgbm', 'models/lightgbm'), ('models/cached', 'models/cached'), (str(flet_web_directory), 'flet_web'), (str(flet_directory / 'controls' / 'material' / 'icons.json'), 'flet/controls/material'), ('src/etf_cockpit/app/assets/icons', 'etf_cockpit/app/assets/icons'), ('src/etf_cockpit/app/assets/fonts', 'etf_cockpit/app/assets/fonts'), ('src/etf_cockpit/app/assets/background', 'etf_cockpit/app/assets/background')] + collect_data_files('etf_cockpit', include_py_files=False) + [('src/etf_cockpit/app/assets/globe', 'etf_cockpit/app/assets/globe'), ('src/etf_cockpit/app/assets/geo', 'etf_cockpit/app/assets/geo')] + programme_data,
    hiddenimports=['flet_web', 'flet_web.patch_index', 'flet_web.uploads', 'flet_web.fastapi', 'flet_web.fastapi.app', 'flet_web.fastapi.flet_app', 'flet_web.fastapi.flet_app_manager', 'flet_web.fastapi.flet_fastapi', 'flet_web.fastapi.flet_oauth', 'flet_web.fastapi.oauth_state', 'flet_web.fastapi.serve_fastapi_web_app', 'fastapi', 'fastapi.staticfiles', 'starlette', 'starlette.middleware.base', 'uvicorn', 'uvicorn.loops.auto', 'uvicorn.lifespan.on', 'uvicorn.protocols.http.auto', 'uvicorn.protocols.websockets.websockets_sansio_impl', 'yfinance', 'curl_cffi', 'bs4', 'peewee', 'multitasking', 'platformdirs', 'pandas._libs._cyutility'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['torch', 'transformers', 'timesfm', 'toto2', 'tensorflow', 'onnxruntime', 'torchaudio', 'torchvision', 'gluonts', 'einops', 'jaxtyping', 'accelerate', 'flet_desktop'],
    noarchive=False,
    optimize=0,
)
# This release runs Flet's local web view. The desktop client payload is not
# used by that mode and its generated font tree is a known PyInstaller copy
# race on Windows; keep the web package deterministic by excluding it from
# the collected payload as well as from module analysis above.
a.datas = [entry for entry in a.datas if 'flet_desktop' not in str(entry[0]).lower() and 'flet_desktop' not in str(entry[1]).lower()]
a.binaries = [entry for entry in a.binaries if 'flet_desktop' not in str(entry[0]).lower() and 'flet_desktop' not in str(entry[1]).lower()]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='ETF_AI_Cockpit',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=str(version_file),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='ETF_AI_Cockpit',
)

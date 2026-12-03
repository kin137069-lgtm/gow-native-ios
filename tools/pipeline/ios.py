"""Experimental native iOS pipeline (macOS arm64 runner -> unsigned IPA).

Same output protocol and profile/recompiler ownership contracts as the Linux
pipeline (tools/pipeline/linux.py): `=== <step> ===`, `@@progress <done> <all>`,
a final `ERROR: <message>` line and exit code 1 on failure.

Two configures: a native macOS arm64 host build (the recompiler and the VU1
generator are host tools) and the iOS device build (runtime only, static
library, linked by the Swift launcher). The game data comes from the private
data repo (kin137069-lgtm/gow-native-ios-data, release `game-data`); the
runner needs a GAME_DATA_TOKEN secret (fine-grained PAT with read access to
that repo) in the environment. The IPA is unsigned and contains no game data:
the disc folder goes into the app's Documents on the device (see docs/ios.md).
"""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[2]
STAGES = ('tools', 'fetch', 'data', 'angle', 'sdl2', 'vu1disc', 'configure-host',
          'vu1gen', 'recomp', 'sync', 'configure-ios', 'build-ios', 'runtime-check',
          'launcher', 'ipa')

ANGLE_URL = 'https://github.com/jeremyfa/build-angle/releases/download/angle-5b05c5b/angle-ios-universal.zip'
ANGLE_SHA256 = 'a37573e5b86111e6f9e1affdc47ed756130239457aef83c9607158dc69a07ef1'
ANGLE_COMMIT = '5b05c5b672b7ef704b7fd0495ff4d16c2e99815c'
SDL2_URL = 'https://github.com/libsdl-org/SDL/releases/download/release-2.32.10/SDL2-2.32.10.tar.gz'
SDL2_SHA256 = '5f5993c530f084535c65a6879e9b26ad441169b3e25d789d83287040a9ca5165'
DATA_REPO = 'kin137069-lgtm/gow-native-ios-data'
DATA_RELEASE = 'game-data'
BUNDLE_ID = 'io.github.gow-native.ios'


def run(args, **kwargs):
    return subprocess.run([str(a) for a in args], check=True, **kwargs)


def output(args, **kwargs):
    return run(args, stdout=subprocess.PIPE, text=True, **kwargs).stdout.strip()


def step(text):
    print(f'=== {text} ===', flush=True)


def atomic_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(text, encoding='utf-8')
    temporary.replace(path)


@contextmanager
def checkout_lock(root):
    import fcntl
    (root / 'data').mkdir(exist_ok=True)
    with (root / 'data/pipeline.lock').open('a+b') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another pipeline is writing this checkout') from None
        yield


def jobs():
    # GitHub macOS arm64 runners: 14 GiB RAM. Same reserve as the other pipelines:
    # one compiler per 1.0 GiB above 4 GiB (measured 0.5 GiB average, 0.64 GiB peak
    # per compiler on the game build).
    try:
        total = int(output(['sysctl', '-n', 'hw.memsize'])) / 1024**3
    except (subprocess.CalledProcessError, ValueError):
        total = 14.0
    return max(1, min((os.cpu_count() or 2) - 1, int(total - 4)))


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def download(url, target, expected_sha256):
    run(['curl', '-sSL', '--retry', '3', '-o', target, url])
    actual = sha256_file(target)
    if actual != expected_sha256:
        raise RuntimeError(f'{target.name}: SHA-256 mismatch (got {actual}, want {expected_sha256})')


def fetch(root):
    config = tomllib.loads((root / 'engine/runtime.toml').read_text(encoding='utf-8'))
    runtime = root / 'engine/runtime'
    if not runtime.exists():
        run(['git', 'clone', config['repository'], runtime])
    git = ['git', '-C', runtime]
    if output(git + ['rev-parse', 'HEAD']) != config['commit']:
        if output(git + ['status', '--porcelain']):
            raise RuntimeError('Runtime has local changes at another commit; preserve them before fetching')
        run(git + ['fetch', 'origin'])
        run(git + ['checkout', '--detach', config['commit']])
    patches = sorted((root / 'engine/patches').glob('*.patch'), key=lambda p: p.name)
    # Match the whole prefix, including overlapping patches and newly added files.
    # The temporary index leaves the user's index and working files untouched.
    with tempfile.TemporaryDirectory(prefix='gow-patches-') as tmp:
        env = os.environ | {'GIT_INDEX_FILE': str(Path(tmp) / 'index')}
        run(git + ['read-tree', 'HEAD'], env=env)
        trees = [output(git + ['write-tree'], env=env)]
        for patch in patches:
            # Retired patches may contain documentation only, as in the Windows chain.
            run(git + ['apply', '--cached', '--allow-empty', patch], env=env)
            trees.append(output(git + ['write-tree'], env=env))
        touched = output(git + ['diff', '--name-only', 'HEAD', trees[-1]], env=env).splitlines()
        run(git + ['read-tree', 'HEAD'], env=env)
        run(git + ['add', '-u'], env=env)
        present = [p for p in touched if (runtime / p).exists()]
        if present:
            run(git + ['add', '-A', '--', *present], env=env)
        current = output(git + ['write-tree'], env=env)
        if current not in trees:
            raise RuntimeError('Runtime differs from the patch chain; preserve local work before retrying')
        for patch in patches[trees.index(current):]:
            run(git + ['apply', '--allow-empty', patch])


class Pipeline:
    def __init__(self, args):
        self.args = args
        self.root = ROOT
        self.runtime = ROOT / 'engine/runtime'
        self.source = self.runtime / 'PS2Recomp'
        self.data = ROOT / 'data' / args.game
        self.build_ios = ROOT / 'data/build-ios' / args.game
        self.build_host = ROOT / 'data/build-host' / args.game
        self.angle_dir = ROOT / 'data/build-ios/angle'
        self.sdl2_prefix = ROOT / 'data/build-ios/sdl2-prefix'
        self.vu1_pregenerated = ROOT / 'data/build-ios/vu1-pregenerated'
        self.profile = tomllib.loads((ROOT / 'games' / args.game / 'game.toml').read_text(encoding='utf-8'))
        self.count = args.jobs or jobs()

    def python(self, script, *args):
        run([sys.executable, '-I', ROOT / script, *args])

    def elf(self):
        return Path(json.loads((self.data / 'languages.json').read_text(encoding='utf-8'))['recompile_elf'])

    def vu1_heads(self):
        # Same heads file as the Linux configure: the microcode images in vu1_capture
        # plus the profile's vu1_native_heads, de-duplicated and sorted.
        captures = self.data / 'vu1_capture'
        sources = [captures / 'vu1n_heads_seen.txt']
        profile_heads = self.profile['runtime'].get('vu1_native_heads')
        if profile_heads:
            sources.append(self.runtime / profile_heads)
        heads = {line.strip().lower() for p in sources if p.exists()
                 for line in p.read_text(encoding='utf-8').splitlines() if re.fullmatch('[0-9a-fA-F]+', line.strip())}
        target = self.data / 'vu1n_heads.txt'
        text = '\n'.join(sorted(heads)) + '\n'
        if not target.exists() or target.read_text(encoding='utf-8') != text:
            atomic_text(target, text)
        return target

    def configure_host(self):
        brand = self.profile['runtime'].get('branding_image')
        extra = [f'-DGOW_BRAND_IMAGE={self.root / "games" / self.args.game / brand if brand else ""}']
        captures = self.data / 'vu1_capture'
        if any(captures.glob('*.bin')):
            self.vu1_heads()
            extra += [f'-DPS2X_VU1_MICROCODE_DIR={captures}',
                      f'-DPS2X_VU1_GENERATOR_SOURCE={self.runtime / self.profile["runtime"]["vu1_generator"]}',
                      f'-DPS2X_VU1N_GEN_OVERRIDE={self.runtime / self.profile["runtime"]["vu1_native_generator"]}']
        # macOS ARM64 uses the runtime's default compiler flags (no -march, no
        # PS2X_CPU_ARCH: that option is x86-only).
        run(['cmake', '-S', self.source, '-B', self.build_host, '-G', 'Ninja',
             '-DCMAKE_C_COMPILER=clang', '-DCMAKE_CXX_COMPILER=clang++',
             f'-DCMAKE_BUILD_TYPE={self.args.config}',
             '-DCMAKE_C_FLAGS_RELEASE=-O3 -DNDEBUG', '-DCMAKE_CXX_FLAGS_RELEASE=-O3 -DNDEBUG',
             '-DPS2X_RELEASE_LTCG=OFF', '-DPS2X_ENABLE_SCCACHE=OFF',
             '-DPS2X_BUILD_STUDIO=OFF', '-DPS2X_BUILD_ANALYZER=OFF', '-DPS2X_BUILD_TEST=OFF',
             '-DPS2X_ENABLE_RUNTIME_LOGS=OFF', '-DPS2X_ENABLE_AGRESSIVE_LOGS=OFF',
             '-DPS2X_ENABLE_IOP_RPC_TRACE=OFF', '-DPS2X_ENABLE_FFMPEG=OFF',
             '-DPS2X_RUNNER_UNITY_BUILD_BATCH_SIZE=8', f'-DPython3_EXECUTABLE={sys.executable}',
             f'-DFETCHCONTENT_UPDATES_DISCONNECTED={"OFF" if "fetch" in self.args.stages else "ON"}', *extra])

    def configure_ios(self, pregenerated=True):
        extra = []
        if pregenerated and self.vu1_pregenerated.exists():
            extra += [f'-DPS2X_VU1_PREGENERATED_DIR={self.vu1_pregenerated}']
        run(['cmake', '-S', self.source, '-B', self.build_ios, '-G', 'Ninja',
             '-DCMAKE_SYSTEM_NAME=iOS', '-DCMAKE_OSX_DEPLOYMENT_TARGET=16.0',
             '-DCMAKE_OSX_ARCHITECTURES=arm64',
             f'-DCMAKE_BUILD_TYPE={self.args.config}',
             f'-DPS2X_SDL2_PREFIX={self.sdl2_prefix}',
             f'-DPS2X_ANGLE_DIR={self.angle_dir}',
             '-DPS2X_ENABLE_DEBUG_UI=OFF',
             '-DPS2X_ENABLE_RUNTIME_LOGS=OFF', '-DPS2X_ENABLE_AGRESSIVE_LOGS=OFF',
             '-DPS2X_ENABLE_IOP_RPC_TRACE=OFF', '-DPS2X_ENABLE_FFMPEG=OFF',
             '-DPS2X_BUILD_TEST=OFF', '-DPS2X_ENABLE_SCCACHE=OFF',
             f'-DPython3_EXECUTABLE={sys.executable}',
             f'-DFETCHCONTENT_UPDATES_DISCONNECTED={"OFF" if "fetch" in self.args.stages else "ON"}', *extra])

    def compile(self, build, target):
        run(['cmake', '--build', build, '--parallel', self.count, '--target', target])
        print('@@progress 1 1', flush=True)

    def find_lib(self, build, name):
        found = sorted(build.rglob(name))
        if not found:
            raise RuntimeError(f'{name} not found under {build}')
        return found[0]

    def execute(self, stage):
        if stage == 'tools':
            step('tools (macOS arm64: git, cmake, ninja, clang, xcodebuild, gh, curl, unzip, zip)')
            missing = [p for p in ('git', 'cmake', 'ninja', 'clang', 'clang++', 'xcodebuild', 'gh', 'curl', 'unzip', 'zip')
                       if not shutil.which(p)]
            if missing:
                raise RuntimeError('Missing tools: ' + ', '.join(missing))
        elif stage == 'fetch':
            step('runtime (PS2Recomp + Tobiichi)')
            fetch(ROOT)
        elif stage == 'data':
            step('game data (private data repo, release game-data)')
            token = os.environ.get('GAME_DATA_TOKEN')
            if not token:
                raise RuntimeError(
                    'GAME_DATA_TOKEN is not set. It is a fine-grained personal access token with read access to '
                    'the private data repo kin137069-lgtm/gow-native-ios-data, added as a repository secret named '
                    'GAME_DATA_TOKEN on the fork kin137069-lgtm/gow-native-ios (same pattern as the Luigi/Minish Cap '
                    'builds: the user creates it himself).')
            download_dir = self.build_ios / 'download'
            if download_dir.exists():
                shutil.rmtree(download_dir)
            download_dir.mkdir(parents=True)
            env = os.environ | {'GH_TOKEN': token}
            run(['gh', 'release', 'download', DATA_RELEASE, '--repo', DATA_REPO,
                 '--pattern', 'disc-usa.tar.500m-*', '--dir', download_dir, '--clobber'], env=env)
            run(['gh', 'release', 'download', DATA_RELEASE, '--repo', DATA_REPO,
                 '--pattern', 'disc-usa.tar.sha256', '--dir', download_dir, '--clobber'], env=env)
            parts = sorted(download_dir.glob('disc-usa.tar.500m-*'))
            if len(parts) != 17:
                raise RuntimeError(f'Expected 17 data parts, got {len(parts)}')
            tar_path = download_dir / 'disc-usa.tar'
            with open(tar_path, 'wb') as out:
                for part in parts:
                    with open(part, 'rb') as handle:
                        shutil.copyfileobj(handle, out, 1 << 20)
            run(['sh', '-c', f'cd {download_dir} && sha256sum -c disc-usa.tar.sha256'])
            self.data.mkdir(parents=True, exist_ok=True)
            with tarfile.open(tar_path) as tar:
                tar.extractall(self.data)
            disc = self.data / 'disc-usa'
            elf = disc / 'SCUS_973.99'
            if not elf.is_file() or elf.stat().st_size != 1911580:
                raise RuntimeError(f'Prepared disc is incomplete: {elf} missing or wrong size')
            manifest = {'game': self.args.game, 'title': self.profile['title'],
                        'recompile_elf': str(elf),
                        'languages': [{'language': 'en', 'label': 'English', 'edition': 'USA',
                                       'elf': str(elf), 'quality': 'original'}]}
            atomic_text(self.data / 'languages.json', json.dumps(manifest, ensure_ascii=False, indent=1) + '\n')
            shutil.rmtree(download_dir)  # parts + tar are redundant once extracted (8.5 GiB each way)
            print(f'Disc ready: {disc} (16 files, original LSNs)', flush=True)
        elif stage == 'angle':
            step('ANGLE (jeremyfa/build-angle angle-5b05c5b, iOS XCFrameworks)')
            archive = self.build_ios / 'angle-ios-universal.zip'
            self.build_ios.mkdir(parents=True, exist_ok=True)
            download(ANGLE_URL, archive, ANGLE_SHA256)
            if self.angle_dir.exists():
                shutil.rmtree(self.angle_dir)
            with zipfile.ZipFile(archive) as zf:
                zf.extractall(self.angle_dir)
            commit = (self.angle_dir / 'commit.txt').read_text(encoding='utf-8').strip()
            if commit != ANGLE_COMMIT:
                raise RuntimeError(f'ANGLE commit mismatch: {commit} (want {ANGLE_COMMIT})')
            for name in ('libEGL.xcframework', 'libGLESv2.xcframework'):
                if not (self.angle_dir / name).is_dir():
                    raise RuntimeError(f'ANGLE is missing {name}')
            archive.unlink()
        elif stage == 'sdl2':
            step('SDL2 2.32.10 (iOS, static, for raylib PLATFORM=SDL)')
            archive = self.build_ios / 'SDL2-2.32.10.tar.gz'
            self.build_ios.mkdir(parents=True, exist_ok=True)
            download(SDL2_URL, archive, SDL2_SHA256)
            source_dir = self.build_ios / 'SDL2-2.32.10'
            if source_dir.exists():
                shutil.rmtree(source_dir)
            with tarfile.open(archive) as tar:
                tar.extractall(self.build_ios)
            if self.sdl2_prefix.exists():
                shutil.rmtree(self.sdl2_prefix)
            build_dir = self.build_ios / 'sdl2-build'
            if build_dir.exists():
                shutil.rmtree(build_dir)
            run(['cmake', '-S', source_dir, '-B', build_dir, '-G', 'Ninja',
                 '-DCMAKE_SYSTEM_NAME=iOS', '-DCMAKE_OSX_DEPLOYMENT_TARGET=16.0',
                 '-DCMAKE_OSX_ARCHITECTURES=arm64', '-DCMAKE_BUILD_TYPE=Release',
                 '-DSDL_SHARED=OFF', '-DSDL_STATIC=ON',
                 f'-DCMAKE_INSTALL_PREFIX={self.sdl2_prefix}'])
            run(['cmake', '--build', build_dir, '--parallel', self.count])
            run(['cmake', '--install', build_dir])
            if not (self.sdl2_prefix / 'lib/cmake/SDL2/SDL2Config.cmake').exists():
                raise RuntimeError('SDL2 install did not produce SDL2Config.cmake (raylib needs it)')
            archive.unlink()
            shutil.rmtree(source_dir)
            shutil.rmtree(build_dir)
        elif stage == 'vu1disc':
            step('VU1 microcode from the disc')
            self.python('tools/disc/vu1_from_disc.py', '--game', self.args.game, '--gen',
                        self.runtime / self.profile['runtime']['vu1_native_generator'], self.elf().parent,
                        self.data / 'vu1_capture')
        elif stage == 'configure-host':
            step('configure (macOS arm64 host, Clang)')
            self.configure_host()
        elif stage == 'vu1gen':
            step('VU1 pregenerated C++ (host generator + vu1n_gen.py)')
            self.compile(self.build_host, 'ps2x_vu1_generator')
            generator = self.find_lib(self.build_host, 'ps2x_vu1_generator')
            captures = self.data / 'vu1_capture'
            generated = self.vu1_pregenerated / 'vu1_generado'
            generated.mkdir(parents=True, exist_ok=True)
            run([generator, generated, captures])
            programa = sorted(generated.glob('programa*.cpp'))
            if len(programa) != 13:
                raise RuntimeError(f'VU1 generator wrote {len(programa)} programa*.cpp files (want 13)')
            vu1n_dir = self.vu1_pregenerated / 'vu1n_generado'
            vu1n_dir.mkdir(parents=True, exist_ok=True)
            self.python(self.runtime / self.profile['runtime']['vu1_native_generator'], vu1n_dir, captures,
                        '--heads', str(self.vu1_heads()), '--parts', '6')
            vu1n = sorted(vu1n_dir.glob('vu1n_*.cpp'))
            if len(vu1n) != 12:
                raise RuntimeError(f'vu1n_gen.py wrote {len(vu1n)} vu1n_*.cpp files (want 12)')
            print(f'VU1 pregenerated: {len(programa)} programa + {len(vu1n)} vu1n files', flush=True)
        elif stage == 'recomp':
            step('recompile the executable')
            self.compile(self.build_host, 'ps2_recomp')
            self.python('tools/pipeline/recompile.py', 'recomp', '--root', ROOT, '--game', self.args.game,
                        '--build', self.build_host, '--codegen', self.args.codegen)
        elif stage == 'sync':
            step('generated code into the runner')
            self.python('tools/pipeline/recompile.py', 'sync', '--root', ROOT, '--game', self.args.game)
            self.python('tools/disc/save_slots.py', '--prepare-data', self.data, '--game', self.args.game)
        elif stage == 'configure-ios':
            step('configure (iOS arm64, ANGLE + SDL2, debug UI off)')
            self.configure_ios()
        elif stage == 'build-ios':
            step('build the game (iOS arm64, static library)')
            self.configure_ios()
            self.compile(self.build_ios, 'ps2EntryRunner')
            atomic_text(ROOT / 'data/build-ios/build-root-ios.txt', str(self.build_ios) + '\n')
        elif stage == 'runtime-check':
            step('build the runtime library (iOS, no disc)')
            self.configure_ios(pregenerated=False)
            self.compile(self.build_ios, 'ps2_runtime')
        elif stage == 'launcher':
            step('launcher (Swift, xcodebuild, unsigned)')
            project = ROOT / 'ios/Launcher/GodOfWar.xcodeproj'
            if not project.is_dir():
                raise RuntimeError(f'Swift launcher project is missing: {project}')
            derived = self.build_ios / 'DerivedData'
            libs = [self.find_lib(self.build_ios, name) for name in
                    ('libps2EntryRunner.a', 'libps2_runtime.a', 'libps2_iop.a', 'libraylib.a')]
            # CMake target `libmpeg2` emits `liblibmpeg2.a` (lib prefix + target
            # name), but the launcher links `-lmpeg2`, so stage a copy under the
            # name the linker expects. (zzz-412)
            mpeg2 = self.find_lib(self.build_ios, 'liblibmpeg2.a')
            staged_mpeg2 = self.build_ios / 'libmpeg2.a'
            shutil.copyfile(mpeg2, staged_mpeg2)
            libs.append(staged_mpeg2)
            sdl2_lib = self.find_lib(self.sdl2_prefix, 'libSDL2.a')
            lib_dirs = sorted({str(p.parent) for p in libs} | {str(sdl2_lib.parent)})
            run(['xcodebuild', '-project', project, '-scheme', 'GodOfWar',
                 '-configuration', 'Release', '-sdk', 'iphoneos',
                 '-derivedDataPath', derived, 'CODE_SIGNING_ALLOWED=NO',
                 f'GOW_LIB_DIRS={" ".join(lib_dirs)}', f'ANGLE_DIR={self.angle_dir}'])
        elif stage == 'ipa':
            step('package the unsigned IPA')
            app = self.build_ios / 'DerivedData/Build/Products/Release-iphoneos/GodOfWar.app'
            if not app.is_dir():
                raise RuntimeError(f'Launcher app is missing: {app} (run the launcher stage first)')
            out_dir = self.build_ios / 'ipa'
            out_dir.mkdir(parents=True, exist_ok=True)
            payload = out_dir / 'Payload'
            if payload.exists():
                shutil.rmtree(payload)
            payload.mkdir()
            shutil.copytree(app, payload / 'GodOfWar.app', symlinks=True)
            ipa = out_dir / 'GodOfWar-unsigned.ipa'
            if ipa.exists():
                ipa.unlink()
            run(['sh', '-c', f'cd {out_dir} && zip -r -y -q GodOfWar-unsigned.ipa Payload'])
            shutil.rmtree(payload)
            self.verify_ipa(app, ipa)
            manifest = {'name': ipa.name, 'size': ipa.stat().st_size,
                        'sha256': sha256_file(ipa), 'bundle_id': BUNDLE_ID,
                        'min_ios': '16.0', 'unsigned': True}
            atomic_text(out_dir / 'manifest.json', json.dumps(manifest, indent=2) + '\n')
            print(f'IPA: {ipa} ({manifest["size"]} B, sha256 {manifest["sha256"]})', flush=True)

    def verify_ipa(self, app, ipa):
        # Unsigned, right bundle id, no game data in the bundle, no personal identifiers.
        import plistlib
        with open(app / 'Info.plist', 'rb') as handle:
            info = plistlib.load(handle)
        if info.get('CFBundleIdentifier') != BUNDLE_ID:
            raise RuntimeError(f'IPA bundle id is {info.get("CFBundleIdentifier")} (want {BUNDLE_ID})')
        if (app / '_CodeSignature').exists():
            raise RuntimeError('IPA is signed (want unsigned)')
        if (app / 'disc-usa').exists() or (app / 'SCUS_973.99').exists():
            raise RuntimeError('IPA contains game data (the disc goes in Documents, not the bundle)')
        for framework in ('libEGL.framework', 'libGLESv2.framework'):
            if not (app / 'Frameworks' / framework).exists():
                raise RuntimeError(f'IPA is missing the embedded ANGLE framework {framework}')
        personal = ('hamza', 'benelfahim', 'ben elfahim', 'kin137069', '0777917507')
        for path in app.rglob('*'):
            if not path.is_file() or path.is_symlink():
                continue
            try:
                blob = path.read_bytes()
            except OSError:
                continue
            lowered = blob.lower()
            for marker in personal:
                if marker.encode() in lowered:
                    raise RuntimeError(f'IPA contains a personal identifier ({marker}) in {path}')


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stages', default='tools,fetch,data,angle,sdl2,vu1disc,configure-host,vu1gen,recomp,sync,configure-ios,build-ios,launcher,ipa')
    parser.add_argument('--game', default='gow1')
    parser.add_argument('--config', choices=('Release', 'RelWithDebInfo'), default='Release')
    parser.add_argument('--codegen', choices=('classic', 'locals'), default='locals')
    parser.add_argument('--jobs', type=int)
    args = parser.parse_args(argv)
    args.stages = args.stages.split(',')
    if any(s not in STAGES for s in args.stages):
        parser.error('Supported iOS stages: ' + ','.join(STAGES))
    if not re.fullmatch('[a-zA-Z0-9_-]+', args.game):
        parser.error('Invalid game identifier')
    if args.jobs is not None and args.jobs < 1:
        parser.error('--jobs must be positive')
    return args


def main():
    args = parse_args()
    if sys.platform != 'darwin' or platform.machine() != 'arm64':
        raise RuntimeError('This entry point requires native macOS arm64; use build.cmd on Windows or linux.py on Linux')
    if sys.version_info < (3, 12):
        raise RuntimeError('Python 3.12 or newer is required')
    # Private process group: cancellation cannot terminate another checkout's build.
    if os.getpgrp() != os.getpid():
        os.setsid()
    def cancel(signum, frame):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        os.killpg(os.getpgrp(), signal.SIGTERM)
        raise RuntimeError('Build cancelled')
    signal.signal(signal.SIGTERM, cancel)
    with checkout_lock(ROOT):
        pipeline = Pipeline(args)
        for stage in args.stages:
            pipeline.execute(stage)


if __name__ == '__main__':
    try:
        main()
    except SystemExit as error:
        if error.code:
            print('ERROR: Invalid iOS pipeline arguments; see --help', flush=True)
            sys.exit(1)
        raise
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print(f'ERROR: {error}', flush=True)
        sys.exit(1)

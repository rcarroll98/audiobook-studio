import argparse
import os
import shutil
import subprocess
import zipfile
from pathlib import Path


ANDROID = Path(__file__).resolve().parent
ROOT = ANDROID.parent


def run(*arguments):
    subprocess.run([str(argument) for argument in arguments], check=True)


def main():
    parser = argparse.ArgumentParser(description='Build the ARM64 Android companion APK.')
    parser.add_argument('--retro', type=Path, default=Path.home() / 'dev' / 'retro')
    parser.add_argument('--sdk', type=Path, default=ANDROID / '.sdk')
    parser.add_argument('--ndk', type=Path)
    parser.add_argument('--release-keystore', type=Path, help='Sign with the release key and read its password from AUDIOBOOK_APK_STORE_PASSWORD.')
    parser.add_argument('--native-notices', type=Path, help='Third-party notices for the compiled Tailcat bridge.')
    args = parser.parse_args()
    if args.release_keystore and (not args.release_keystore.is_file() or not os.environ.get('AUDIOBOOK_APK_STORE_PASSWORD')):
        parser.error('Release signing requires an existing keystore and AUDIOBOOK_APK_STORE_PASSWORD.')
    if args.release_keystore and (not args.native_notices or not args.native_notices.is_file()):
        parser.error('Supply the compiled Tailcat bridge notices for a release build.')
    retro = args.retro.resolve()
    sdk = args.sdk.resolve()
    ndk = (args.ndk or retro / 'native/build/android-tools/ndk-extracted/android-ndk-r29').resolve()
    platform = sdk / 'platforms/android-35/android.jar'
    tools = next(path for path in (sdk / 'build-tools/35.0.0', sdk / 'build-tools/android-15') if path.is_dir())
    android_lib = retro / 'dotnet/RetroHub.App/Platforms/Android/libs/arm64-v8a/libretrohub_tailcat.so'
    windows_lib = retro / 'native/build/tailcat/retrohub_tailcat.dll'
    license_file = retro / 'native/tailcat/LICENSE-tailcat.txt'
    compiler = ndk / 'toolchains/llvm/prebuilt/windows-x86_64/bin/aarch64-linux-android28-clang.cmd'
    for path in (platform, android_lib, windows_lib, license_file, compiler):
        if not path.is_file():
            raise SystemExit(f'Missing build input: {path}')

    build = ANDROID / 'build'
    classes = build / 'classes'
    dex = build / 'dex'
    for directory in (classes, dex, ROOT / 'tailcat'):
        directory.mkdir(parents=True, exist_ok=True)
    shutil.copy2(windows_lib, ROOT / 'tailcat' / windows_lib.name)
    shutil.copy2(license_file, ROOT / 'tailcat' / 'LICENSE.txt')

    run('javac', '--release', '8', '-encoding', 'UTF-8', '-classpath', platform, '-d', classes, *sorted((ANDROID / 'src').glob('*.java')))
    run('java', '-cp', tools / 'lib/d8.jar', 'com.android.tools.r8.D8', '--min-api', '28', '--lib', platform,
        '--output', dex, *sorted(classes.rglob('*.class')))
    jni = build / 'libaudiobook_tailcat_jni.so'
    run(os.environ.get('ComSpec', 'cmd.exe'), '/d', '/c', 'call', compiler, '-shared', '-Wl,-z,max-page-size=16384',
        '-o', jni, ANDROID / 'native/tailcat_jni.c', android_lib)
    unsigned = build / 'unsigned.apk'
    aligned = build / 'aligned.apk'
    run(tools / 'aapt2.exe', 'link', '-I', platform, '--manifest', ANDROID / 'AndroidManifest.xml', '-o', unsigned)
    with zipfile.ZipFile(unsigned, 'a') as apk:
        for path in sorted(dex.glob('classes*.dex')):
            apk.write(path, path.name)
        for path in (android_lib, jni):
            apk.write(path, 'lib/arm64-v8a/' + path.name)
        apk.write(license_file, 'assets/Tailcat-LICENSE.txt')
        if args.native_notices:
            apk.write(args.native_notices, 'assets/ThirdPartyNotices.txt')
        if (ROOT / 'LICENSE').is_file():
            apk.write(ROOT / 'LICENSE', 'assets/AudiobookStudio-LICENSE.txt')
        apk.write(ROOT / 'web/cast-portraits.png', 'assets/cast-portraits.png')
    run(tools / 'zipalign.exe', '-f', '-P', '16', '4', unsigned, aligned)

    key = args.release_keystore or ANDROID / 'debug.jks'
    if not args.release_keystore and not key.exists():
        run('keytool', '-genkeypair', '-keystore', key, '-storepass', 'android', '-keypass', 'android', '-alias', 'audiobook',
            '-keyalg', 'RSA', '-keysize', '2048', '-validity', '10000', '-dname', 'CN=Audiobook Studio Development')
    apk = ROOT / 'Audiobook Studio.apk'
    signer = ('java', '-jar', tools / 'lib/apksigner.jar')
    password = 'env:AUDIOBOOK_APK_STORE_PASSWORD' if args.release_keystore else 'pass:android'
    run(*signer, 'sign', '--ks', key, '--ks-pass', password, '--ks-key-alias', 'audiobook', '--out', apk, aligned)
    run(*signer, 'verify', '--verbose', apk)
    run(tools / 'zipalign.exe', '-c', '-P', '16', '4', apk)
    apk.with_suffix('.apk.idsig').unlink(missing_ok=True)
    print(apk)


if __name__ == '__main__':
    main()

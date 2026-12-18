"""Check Android staging and device targeting without requiring an SDK or emulator."""

import hashlib
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from compilation_scripts import build_manifest as manifest, build_support
from compilation_scripts import android_runtime, android_tools, test_android_build as launcher
from data.io.game_files import LOCAL_ASSETS_DIR, asset_source_root


ROOT = Path(__file__).resolve().parent.parent
WEB_BOOTSTRAP = f'<script src="{manifest.ANDROID_RUNTIME_CDN}{manifest.ANDROID_RUNTIME_LOADER}" data-python="{manifest.ANDROID_RUNTIME_PYTHON}"></script>\n'


class AndroidPackagingTests(unittest.TestCase):
    def test_staging_refreshes_web_assets_and_retains_incremental_files(self):
        runtime_bytes = b"bundled interpreter"
        runtime_name = "interpreter/main.wasm"
        inventory = {runtime_name: hashlib.sha256(runtime_bytes).hexdigest()}
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(manifest, "ANDROID_RUNTIME_FILES", inventory), \
                patch.object(android_runtime.urllib.request, "urlopen", return_value=io.BytesIO(runtime_bytes)) as download:
            root = Path(temporary)
            for name in manifest.ANDROID_PROJECT_FILES:
                target = root / manifest.ANDROID_PROJECT_DIR / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((ROOT / manifest.ANDROID_PROJECT_DIR / name).read_bytes())
            icon = root / LOCAL_ASSETS_DIR / manifest.ANDROID_ICON
            icon.parent.mkdir(parents=True)
            icon.write_bytes((ROOT / asset_source_root(ROOT, LOCAL_ASSETS_DIR) / manifest.ANDROID_ICON).read_bytes())
            web = root / "browser-output"
            web.mkdir()
            (web / "index.html").write_text(WEB_BOOTSTRAP + "current game: game.tar.gz")
            (web / "game.tar.gz").write_bytes(b"game archive")
            (web / "game.apk").write_bytes(b"redundant web ZIP archive")
            destination = root / "wrapper-output"
            build_support.stage_android_project(root, web, destination)
            assets = destination / "app/src/main/assets/www"
            runtime = assets.parent / "runtime"
            self.assertEqual((runtime / runtime_name).read_bytes(), runtime_bytes)
            (runtime / "obsolete-runtime.js").write_bytes(b"old interpreter")
            (assets / "removed-asset.dat").write_bytes(b"old")
            (assets / "game.apk").write_bytes(b"left over from an older Android build")
            (destination / "compile-cache.dat").write_bytes(b"keep")
            (web / "index.html").write_text(WEB_BOOTSTRAP + "updated game: game.tar.gz")
            build_support.stage_android_project(root, web, destination)
            self.assertEqual((assets / "index.html").read_text(), WEB_BOOTSTRAP + "updated game: game.tar.gz.bin")
            self.assertEqual((assets / "game.tar.gz.bin").read_bytes(), b"game archive")
            self.assertEqual((web / "index.html").read_text(), WEB_BOOTSTRAP + "updated game: game.tar.gz")
            self.assertEqual((web / "game.tar.gz").read_bytes(), b"game archive")
            self.assertFalse((assets / "game.apk").exists())
            self.assertEqual((web / "game.apk").read_bytes(), b"redundant web ZIP archive")
            self.assertFalse((assets / "removed-asset.dat").exists())
            self.assertEqual((destination / "compile-cache.dat").read_bytes(), b"keep")
            self.assertTrue((destination / "app/src/main/res/drawable/icon.png").is_file())
            self.assertEqual((runtime / runtime_name).read_bytes(), runtime_bytes)
            self.assertFalse((runtime / "obsolete-runtime.js").exists())
            download.assert_called_once()

    def test_staging_rejects_output_outside_workspace(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary, "workspace")
            root.mkdir()
            with self.assertRaises(ValueError):
                build_support.stage_android_project(root, root, root.parent / "elsewhere")

    def test_sdk_environment_override(self):
        with tempfile.TemporaryDirectory() as temporary:
            sdk = Path(temporary, "custom-sdk")
            (sdk / "platform-tools").mkdir(parents=True)
            with patch.dict("os.environ", {"ANDROID_HOME": str(sdk)}, clear=True):
                self.assertEqual(android_tools.android_sdk(), sdk.resolve())


class AndroidRuntimeTests(unittest.TestCase):
    def test_web_build_must_match_the_bundled_interpreter(self):
        android_runtime.validate_web_runtime(WEB_BOOTSTRAP)
        for index in ("", WEB_BOOTSTRAP.replace("pythons.js", "other.js"), WEB_BOOTSTRAP.replace(manifest.ANDROID_RUNTIME_PYTHON, "python0.0"), WEB_BOOTSTRAP.replace(manifest.ANDROID_RUNTIME_CDN, "https://example.invalid/")):
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, "Unsupported Pygbag runtime"):
                android_runtime.validate_web_runtime(index)

    def test_corrupt_cache_is_replaced_and_verified_cache_needs_no_network(self):
        content = b"verified runtime"
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(manifest, "ANDROID_RUNTIME_FILES", {"main.wasm": hashlib.sha256(content).hexdigest()}), \
                patch.object(android_runtime.urllib.request, "urlopen", return_value=io.BytesIO(content)) as download:
            target = Path(temporary, "main.wasm")
            target.write_bytes(b"partial or obsolete runtime")
            android_runtime.download_runtime(temporary)
            self.assertEqual(target.read_bytes(), content)
            android_runtime.download_runtime(temporary)
            download.assert_called_once()
            self.assertEqual(download.call_args.args[0].full_url, manifest.ANDROID_RUNTIME_CDN + "main.wasm")

    def test_failed_download_does_not_publish_partial_runtime(self):
        expected = hashlib.sha256(b"complete runtime").hexdigest()
        for response in (io.BytesIO(b"truncated runtime"), OSError("offline")):
            with self.subTest(response=response), tempfile.TemporaryDirectory() as temporary, \
                    patch.object(manifest, "ANDROID_RUNTIME_FILES", {"main.wasm": expected}), \
                    patch.object(android_runtime.urllib.request, "urlopen") as download:
                target = Path(temporary, "main.wasm")
                target.write_bytes(b"previous cache")
                if isinstance(response, OSError):
                    download.side_effect = response
                else:
                    download.return_value = response
                with self.assertRaises((ValueError, OSError)):
                    android_runtime.download_runtime(temporary)
                self.assertEqual(target.read_bytes(), b"previous cache")
                self.assertFalse(target.with_name("main.wasm.download").exists())


class AndroidLauncherTests(unittest.TestCase):
    def test_multiple_devices_require_an_explicit_target(self):
        with patch.object(launcher, "connected_devices", return_value=[
                ("emulator-5554", "device"), ("phone", "device")]), \
                patch.object(android_tools, "sdk_tool", return_value="adb"), \
                patch.object(launcher.subprocess, "Popen") as spawn:
            with self.assertRaisesRegex(ValueError, "Several Android devices"):
                launcher.select_device(Path("sdk"), {})
            spawn.assert_not_called()
            self.assertEqual(launcher.select_device(Path("sdk"), {}, serial="phone"), ("adb", "phone"))

    def test_unauthorized_device_does_not_wait_or_install(self):
        with patch.object(launcher, "connected_devices", return_value=[("phone", "unauthorized")]), \
                patch.object(launcher.time, "sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "approve"):
                launcher.wait_for_boot("adb", {}, "phone")
            sleep.assert_not_called()

    def test_install_failure_does_not_launch_old_app(self):
        with tempfile.TemporaryDirectory() as temporary:
            apk = Path(temporary, "game.apk")
            apk.write_bytes(b"fixture")
            with patch.object(android_tools, "android_sdk", return_value=Path("sdk")), \
                    patch.object(launcher, "select_device", return_value=("adb", "phone")), \
                    patch.object(launcher, "wait_for_boot"), \
                    patch.object(launcher, "adb_run", side_effect=subprocess.CalledProcessError(
                        1, ["adb", "install"], stderr="INSTALL_FAILED_UPDATE_INCOMPATIBLE")) as run:
                self.assertEqual(launcher.main(["--apk", str(apk), "--no-logs"]), 1)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[2:5], ("-s", "phone", "install"))

    def test_missing_apk_does_not_start_an_emulator(self):
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(launcher, "select_device") as select:
            self.assertEqual(launcher.main(["--apk", str(Path(temporary, "missing.apk"))]), 1)
            select.assert_not_called()


class AndroidNetworkTests(unittest.TestCase):
    """The app sends LLM requests itself (AndroidHttp.java)."""

    MAIN = ROOT / "compilation_scripts" / "android" / "app" / "src" / "main"

    def test_plain_http_is_allowed_only_to_this_phone(self):
        import xml.etree.ElementTree as ET
        android = "{http://schemas.android.com/apk/res/android}"
        application = ET.parse(self.MAIN / "AndroidManifest.xml").getroot().find("application")
        self.assertEqual(application.get(android + "networkSecurityConfig"), "@xml/network_security_config")
        self.assertIsNone(application.get(android + "usesCleartextTraffic"))
        config = ET.parse(self.MAIN / "res" / "xml" / "network_security_config.xml").getroot()
        self.assertEqual(config.find("base-config").get("cleartextTrafficPermitted"), "false")
        local = config.find("domain-config")
        self.assertEqual(local.get("cleartextTrafficPermitted"), "true")
        self.assertEqual([(domain.text, domain.get("includeSubdomains")) for domain in local.findall("domain")],
                         [("localhost", "false"), ("127.0.0.1", "false")])

    def test_the_game_page_gets_the_bridge_that_fetch_uses(self):
        activity = (self.MAIN / "java" / "org" / "greaterdiplomacy" / "gd5" / "MainActivity.java").read_text()
        self.assertIn('addJavascriptInterface(http, "GD5AndroidHttp")', activity)
        self.assertIn("http.close()", activity)


if __name__ == "__main__":
    unittest.main()

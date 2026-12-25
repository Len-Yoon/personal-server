import unittest
from pathlib import Path

from pip._vendor.packaging.requirements import Requirement
from pip._vendor.packaging.utils import canonicalize_name
from pip._vendor.packaging.version import Version


ROOT = Path(__file__).resolve().parents[1]
MULTIPART_SERVICES = {"book-memo", "crawler-worker", "portal-web", "youtube-memo"}
SECURITY_PINS = {
    "python-multipart": ("0.0.31", MULTIPART_SERVICES),  # GHSA-v9pg-7xvm-68hf
    "jinja2": ("3.1.6", MULTIPART_SERVICES | {"trade-results"}),  # GHSA-cpwx-vrp4-4pq7
}


def read_requirements(path):
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.partition("#")[0].strip()
        if line:
            yield Requirement(line)


class ServiceDependencySecurityTests(unittest.TestCase):
    def test_service_requirements_pin_security_fixes(self):
        for package, (minimum, services) in SECURITY_PINS.items():
            for service in sorted(services):
                with self.subTest(package=package, service=service):
                    requirements = read_requirements(ROOT / service / "requirements.txt")
                    pins = [req for req in requirements if canonicalize_name(req.name) == package]
                    self.assertEqual(len(pins), 1)
                    self.assertIsNone(pins[0].marker)
                    self.assertEqual(len(pins[0].specifier), 1)
                    pin = next(iter(pins[0].specifier))
                    self.assertEqual(pin.operator, "==")
                    self.assertGreaterEqual(Version(pin.version), Version(minimum))

    def test_browser_requirements_do_not_reintroduce_service_dependencies(self):
        for requirement in read_requirements(ROOT / "tests/browser/requirements.browser.txt"):
            self.assertNotIn(canonicalize_name(requirement.name), SECURITY_PINS)


if __name__ == "__main__":
    unittest.main()

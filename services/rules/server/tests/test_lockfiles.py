"""Stack from lock files (PLAN Task D5, DESIGN 13.6): the parsers of ``adapters.driven.lockfiles`` on real fragments and the
dictionary ``discovery/stack.yaml`` read by ``adapters.driven.stack_yaml``.

Seam (the adapters as built; ``ports.discovery.ManifestParser`` is the port):

    lockfiles.parse(format, path, data: bytes) -> (list[PkgDep], note | None)     never raises; a broken file is ([], note)
    PkgDep: root (filled by the caller), ecosystem, name, version, exact, source = "<path>:<line>" | "<path> (діапазон, без lock-файла)"
    formats: uv-lock | npm-lock | requirements | package-json | go-mod | pyproject
    stack_yaml.parse_stack(mapping) -> StackConfig (ValueError names the field); YamlStackSource(path).load() -> (StackConfig, sha256)

Fixtures are verbatim files of the two repositories (``testdata/lockfiles``).  No network, no clock.
"""
import hashlib
import os
import unittest
from pathlib import Path

from discovery_support import SAMPLE_SNAPSHOT, DEMO_SNAPSHOT, EXT_LANGUAGES, LOCKFILES, snapshot

FORMATS = ("uv-lock", "npm-lock", "requirements", "package-json", "go-mod", "pyproject")
DEFAULT_PATH = {"uv-lock": "uv.lock", "npm-lock": "package-lock.json", "requirements": "requirements.txt",
                "package-json": "package.json", "go-mod": "go.mod", "pyproject": "pyproject.toml"}


def stack_yaml_path() -> Path:
    path = Path(os.environ.get("RULES_DISCOVERY_DIR", "/discovery")) / "stack.yaml"
    if not path.is_file():
        raise AssertionError(f"{path} is missing: services/rules/discovery/stack.yaml must exist and be mounted at /discovery "
                             "(run-tests.sh mounts it as soon as the directory exists)")
    return path


def lock(name: str) -> bytes:
    return (LOCKFILES / name).read_bytes()


def run(fmt: str, data: bytes, path: str | None = None):
    from adapters.driven.lockfiles import parse

    return parse(fmt, path or DEFAULT_PATH[fmt], data)


def deps_of(fmt: str, data: bytes, path: str | None = None) -> dict:
    return {d.name: d for d in run(fmt, data, path)[0]}


def line_of(data: bytes, needle: str) -> int:
    """Independent of the parser: the first line holding ``needle`` (1-based)."""
    for i, line in enumerate(data.decode().splitlines(), 1):
        if needle in line:
            return i
    raise AssertionError(needle)


class UvLockTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = lock("uv.lock")
        cls.deps = deps_of("uv-lock", cls.data, "server/uv.lock")

    def test_fastapi_and_sqlalchemy_have_their_exact_versions_and_lines(self):
        self.assertEqual((self.deps["fastapi"].version, self.deps["fastapi"].exact), ("0.118.0", True))
        self.assertEqual(self.deps["sqlalchemy"].version, "2.1.8")
        self.assertEqual(self.deps["fastapi"].source, f"server/uv.lock:{line_of(self.data, 'name = \"fastapi\"')}")
        self.assertEqual(self.deps["fastapi"].source, "server/uv.lock:10")
        self.assertEqual(self.deps["sqlalchemy"].source, "server/uv.lock:24")

    def test_the_ecosystem_is_pypi(self):
        self.assertEqual({d.ecosystem for d in self.deps.values()}, {"pypi"})

    def test_every_package_of_the_file_is_listed_once(self):
        names = [d.name for d in run("uv-lock", self.data)[0]]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(self.data.decode().count("[[package]]"), len(names))

    def test_a_good_file_has_no_note(self):
        self.assertIsNone(run("uv-lock", self.data)[1])


class RequirementsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = lock("requirements-lock.txt")
        cls.deps = deps_of("requirements", cls.data, "api/requirements-lock.txt")

    def test_fastapi_is_pinned_with_its_line(self):
        self.assertEqual((self.deps["fastapi"].version, self.deps["fastapi"].exact), ("0.162.0", True))
        self.assertEqual(self.deps["fastapi"].source, f"api/requirements-lock.txt:{line_of(self.data, 'fastapi==0.162.0')}")
        self.assertEqual(self.deps["fastapi"].source, "api/requirements-lock.txt:36")

    def test_comments_are_not_packages(self):
        self.assertFalse([n for n in self.deps if n.startswith("#") or " " in n])

    def test_the_spelling_of_the_file_is_kept(self):
        self.assertEqual(self.deps["SQLAlchemy"].version, "2.1.4")  # the domain compares PEP 503 names case-insensitively

    def test_extras_markers_and_inline_comments_do_not_break_the_line(self):
        text = b"uvicorn[standard]==0.40.0 ; python_version >= '3.11'  # why\nplain==1.0\n-r other.txt\n--hash=sha256:ab\n\n"
        got = deps_of("requirements", text)
        self.assertEqual({k: v.version for k, v in got.items() if k in ("uvicorn", "plain")}, {"uvicorn": "0.40.0", "plain": "1.0"})
        self.assertTrue(got["uvicorn"].exact and got["plain"].exact)

    def test_a_range_in_a_plain_requirements_file_is_not_exact(self):
        got = deps_of("requirements", b"fastapi>=0.100\nredis==6.0.0\n", "api/requirements.txt")
        self.assertFalse(got["fastapi"].exact)
        self.assertTrue(got["redis"].exact)


class GoModTest(unittest.TestCase):
    def test_the_requires_with_their_lines(self):
        data = lock("go.mod")
        deps = deps_of("go-mod", data, "gateway/go.mod")
        msg = deps["github.com/coder/websocket"]
        self.assertEqual((msg.version, msg.exact, msg.ecosystem), ("v2.2.0", True, "go"))
        self.assertEqual(msg.source, f"gateway/go.mod:{line_of(data, 'coder/websocket')}")
        self.assertEqual(deps["github.com/redis/go-redis/v9"].version, "v9.23.0")

    def test_the_module_go_and_toolchain_lines_are_not_dependencies(self):
        names = set(deps_of("go-mod", lock("go.mod")))
        self.assertTrue(all("/" in n for n in names))
        self.assertNotIn("github.com/example/gateway", names)

    def test_a_single_line_require_and_an_indirect_marker(self):
        got = deps_of("go-mod", b"module m\n\nrequire github.com/a/b v1.2.3\nrequire (\n\tgithub.com/c/d v0.1.0 // indirect\n)\n")
        self.assertEqual({k: v.version for k, v in got.items()}, {"github.com/a/b": "v1.2.3", "github.com/c/d": "v0.1.0"})


class NpmLockTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = lock("package-lock.json")
        cls.deps = deps_of("npm-lock", cls.data, "web/package-lock.json")

    def test_react_is_exact_from_the_lock_file(self):
        self.assertEqual((self.deps["react"].version, self.deps["react"].exact), ("19.3.1", True))
        self.assertEqual(self.deps["react"].source, f"web/package-lock.json:{line_of(self.data, 'node_modules/react\"')}")

    def test_scoped_packages_keep_their_scope(self):
        self.assertEqual(self.deps["@mediapipe/tasks-vision"].version, "1.2.2")

    def test_the_root_entry_of_the_project_is_not_a_package(self):
        self.assertNotIn("sample-web", self.deps)
        self.assertNotIn("", self.deps)

    def test_a_nested_copy_does_not_replace_the_top_level_version(self):
        text = (b'{"lockfileVersion": 3, "packages": {"": {"name": "r"}, "node_modules/a": {"version": "2.0.0"},'
                b' "node_modules/b/node_modules/a": {"version": "1.0.0"}, "node_modules/b": {"version": "3.0.0"}}}')
        self.assertEqual({k: v.version for k, v in deps_of("npm-lock", text).items()}, {"a": "2.0.0", "b": "3.0.0"})


class PackageJsonWithoutLockTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.deps = deps_of("package-json", lock("package.json"), "frontend/package.json")

    def test_next_is_a_range_marked_without_a_lock_file(self):
        nxt = self.deps["next"]
        self.assertEqual((nxt.version, nxt.exact), ("16.4.*", False))
        self.assertIn("без lock-файла", nxt.source)
        self.assertTrue(nxt.source.startswith("frontend/package.json"))

    def test_a_pinned_version_in_the_manifest_is_exact(self):
        self.assertEqual((self.deps["react"].version, self.deps["react"].exact), ("19.3.1", True))

    def test_dependencies_and_dev_dependencies_both_count(self):
        got = deps_of("package-json", b'{"dependencies": {"a": "1.0.0"}, "devDependencies": {"b": "^2.0.0"}}')
        self.assertEqual(set(got), {"a", "b"})
        self.assertFalse(got["b"].exact)

    def test_git_and_file_specifiers_are_never_exact(self):
        got = deps_of("package-json", b'{"dependencies": {"x": "git+ssh://evil.example/x.git", "y": "file:../../etc", "z": "latest"}}')
        self.assertFalse(any(d.exact for d in got.values()))


class PyprojectTest(unittest.TestCase):
    def test_dependencies_of_pyproject_are_read_as_ranges_unless_pinned(self):
        text = b'[project]\nname = "p"\ndependencies = ["fastapi>=0.100", "redis==6.0.0"]\n'
        got = deps_of("pyproject", text, "server/pyproject.toml")
        self.assertFalse(got["fastapi"].exact)
        self.assertEqual(got["redis"].version, "6.0.0")


class BrokenInputTest(unittest.TestCase):
    """A broken file never takes the service down: an empty list and a note that says why."""

    def test_every_format_survives_garbage_and_empty_input(self):
        for fmt in FORMATS:
            for junk in (b"", b"\x00\xff\xfe", b"{{{ not json or toml", b"[[package]\nname =", "ключ = «значення»".encode()):
                deps, note = run(fmt, junk)  # must not raise
                self.assertIsInstance(deps, list, f"{fmt} {junk!r}")
                self.assertTrue(note is None or isinstance(note, str))

    def test_broken_toml_gives_an_empty_list_and_a_note_with_the_path(self):
        deps, note = run("uv-lock", b'[[package]]\nname = "x"\nversion = ', "server/uv.lock")
        self.assertEqual(deps, [])
        self.assertIn("server/uv.lock", note)

    def test_broken_json_gives_an_empty_list_and_a_note(self):
        for fmt in ("npm-lock", "package-json"):
            deps, note = run(fmt, b'{"packages": {')
            self.assertEqual(deps, [], fmt)
            self.assertTrue(note, fmt)

    def test_an_unknown_format_is_an_empty_list_and_a_note_naming_it(self):
        from adapters.driven.lockfiles import parse

        deps, note = parse("cargo-lock", "Cargo.lock", b"[[package]]\nname='x'\n")
        self.assertEqual(deps, [])
        self.assertIn("cargo-lock", note)

    def test_notes_never_echo_the_content(self):
        for fmt in ("package-json", "npm-lock", "uv-lock"):
            _, note = run(fmt, b'{"password": "hunter2-NEEDLE", ')
            self.assertNotIn("hunter2", note or "")


class StackYamlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from adapters.driven.stack_yaml import YamlStackSource

        cls.stack, cls.digest = YamlStackSource(str(stack_yaml_path())).load()

    def test_the_languages_cover_the_extensions_of_the_snapshots(self):
        for ext, lang in EXT_LANGUAGES.items():
            self.assertEqual(self.stack.languages.get(ext), lang, ext)

    def test_every_manifest_format_is_one_the_parsers_know(self):
        formats = {fmt for _, fmt in self.stack.manifests}
        self.assertTrue(formats)
        self.assertLessEqual(formats, set(FORMATS))

    def test_the_manifests_name_the_files_of_both_projects(self):
        from domain.globs import glob_match

        for path, fmt in (("server/uv.lock", "uv-lock"), ("api/requirements-lock.txt", "requirements"),
                          ("web/package-lock.json", "npm-lock"), ("frontend/package.json", "package-json"),
                          ("gateway/go.mod", "go-mod")):
            self.assertIn(fmt, [f for g, f in self.stack.manifests if glob_match(g, path)], path)

    def test_the_frameworks_include_every_package_the_snapshots_show(self):
        for name in (SAMPLE_SNAPSHOT, DEMO_SNAPSHOT):
            for eco, names in snapshot(name)["frameworks"].items():
                missing = set(names) - set(self.stack.frameworks.get(eco, ()))
                self.assertFalse(missing, f"{name} {eco}: {sorted(missing)}")

    def test_the_digest_is_the_sha256_of_the_file_so_an_edit_changes_the_input_key(self):
        self.assertEqual(self.digest, hashlib.sha256(stack_yaml_path().read_bytes()).hexdigest())

    def test_a_missing_file_is_an_error_not_an_empty_vocabulary(self):
        from adapters.driven.stack_yaml import YamlStackSource

        with self.assertRaises(OSError):
            YamlStackSource("/no/such/stack.yaml").load()

    def test_bad_fields_are_rejected_with_their_names(self):
        from adapters.driven.stack_yaml import parse_stack

        good = {"languages": {".py": "python"}, "manifests": [{"glob": "**/x", "format": "go-mod"}], "frameworks": {"pypi": ["fastapi"]}}
        parse_stack(good)
        cases = {"languages": {**good, "languages": {"py": "python"}},
                 "manifests[0]": {**good, "manifests": [{"glob": "**/x"}]},
                 "frameworks.rubygems": {**good, "frameworks": {"rubygems": ["rails"]}},
                 "frameworks.pypi": {**good, "frameworks": {"pypi": "fastapi"}}}
        for field, data in cases.items():
            with self.assertRaises(ValueError, msg=field) as cm:
                parse_stack(data)
            self.assertIn(field, str(cm.exception))


class LanguageShareTest(unittest.TestCase):
    """Languages by share of source files; ``language_share_min`` cuts a language with 4 %."""

    def shares(self, paths, share_min):
        from domain.discovery.facts import StackConfig
        from domain.discovery.stack import language_shares

        return language_shares(paths, StackConfig(languages=EXT_LANGUAGES), share_min)

    def test_a_language_with_four_percent_is_cut_at_five(self):
        paths = [f"a/{i}.py" for i in range(96)] + [f"a/{i}.go" for i in range(4)]
        self.assertEqual([(r["language"], r["files"]) for r in self.shares(paths, 0.05)], [("python", 96)])
        self.assertEqual(len(self.shares(paths, 0.04)), 2)

    def test_the_share_is_by_file_count_biggest_first(self):
        rows = self.shares([*(f"a/{i}.ts" for i in range(3)), *(f"a/{i}.py" for i in range(7))], 0.05)
        self.assertEqual([r["language"] for r in rows], ["python", "typescript"])
        self.assertAlmostEqual(rows[0]["share"], 0.7)

    def test_files_without_a_language_do_not_count(self):
        rows = self.shares(["README", "a.json", "b.py"], 0.05)
        self.assertEqual([(r["language"], r["share"]) for r in rows], [("python", 1.0)])


if __name__ == "__main__":
    unittest.main()

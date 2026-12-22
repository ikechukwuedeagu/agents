#!/usr/bin/env python3
"""Install generated Antigravity artifacts into the user's agy plugins directory."""

from __future__ import annotations

import argparse
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
GENERATED_ROOT = REPO_ROOT / ".antigravity"
MANAGED_MARKER = ".antigravity-repo-managed"


@dataclass
class InstallReport:
    linked: int = 0
    unchanged: int = 0
    removed: int = 0
    migrated: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def default_config_dir(env: dict[str, str] | None = None) -> Path:
    resolved: dict[str, str] = env if env is not None else dict(os.environ)
    if resolved.get("ANTIGRAVITY_CONFIG_DIR"):
        return Path(resolved["ANTIGRAVITY_CONFIG_DIR"]).expanduser()
    return Path.home() / ".gemini" / "config"


def default_legacy_config_dir() -> Path:
    """The directory installs used before agy moved plugins to ``~/.gemini/config``."""
    return Path.home() / ".gemini" / "antigravity-cli"


def _is_relative_to(child: Path, parent: Path) -> bool:
    try:
        child.resolve(strict=False).relative_to(parent.resolve(strict=False))
    except ValueError:
        return False
    return True


def _generated_plugins(repo_root: Path, selected: list[str] | None = None) -> list[Path]:
    generated_root = repo_root / ".antigravity" / "plugins"
    if not generated_root.is_dir():
        raise FileNotFoundError(
            f"No artifacts found under {generated_root}; "
            "run `make generate HARNESS=antigravity` first"
        )
    plugins = sorted(p for p in generated_root.iterdir() if p.is_dir())
    if not plugins:
        raise FileNotFoundError(
            f"No plugin directories found under {generated_root}; "
            "run `make generate HARNESS=antigravity` first"
        )
    if selected is not None:
        wanted = {name.strip() for name in selected if name.strip()}
        available = {p.name: p for p in plugins}
        missing = sorted(wanted - set(available))
        if missing:
            raise FileNotFoundError(
                f"Requested plugin(s) not found under {generated_root}: {', '.join(missing)}"
            )
        plugins = [available[name] for name in sorted(wanted)]
    return plugins


def _is_repo_copy(path: Path, generated_root: Path) -> bool:
    if path.is_symlink() or not path.is_dir():
        return False
    marker = path / MANAGED_MARKER
    if not marker.is_file():
        return False
    try:
        recorded = Path(marker.read_text(encoding="utf-8").strip())
    except OSError:
        return False
    return _is_relative_to(recorded, generated_root)


def _copy_one(src: Path, dst: Path, *, force: bool, report: InstallReport) -> None:
    if dst.is_symlink():
        if not force:
            report.errors.append(
                f"{dst} already exists as a symlink; rerun with --force to replace it with a copy"
            )
            return
        dst.unlink()
    elif dst.exists():
        if _is_repo_copy(dst, src.parent):
            shutil.rmtree(dst)
        elif not force:
            report.errors.append(f"{dst} already exists and is not repo-managed; refusing to overwrite")
            return
        else:
            report.errors.append(f"{dst} already exists and is not a symlink; refusing to overwrite")
            return
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst)
    (dst / MANAGED_MARKER).write_text(str(src.resolve()) + "\n", encoding="utf-8")
    report.linked += 1


def _link_one(
    src: Path, dst: Path, *, force: bool, copy_mode: bool, report: InstallReport
) -> None:
    if copy_mode:
        _copy_one(src, dst, force=force, report=report)
        return
    if dst.is_symlink():
        if dst.resolve(strict=False) == src:
            report.unchanged += 1
            return
        if not force:
            report.errors.append(
                f"{dst} already exists as a symlink to {dst.resolve(strict=False)}; "
                "rerun with FORCE=1 to replace symlink conflicts"
            )
            return
        dst.unlink()
    elif dst.exists():
        report.errors.append(f"{dst} already exists and is not a symlink; refusing to overwrite")
        return

    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        dst.symlink_to(src, target_is_directory=src.is_dir())
        report.linked += 1
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            _copy_one(src, dst, force=force, report=report)
            return
        report.errors.append(f"failed to link {dst} -> {src}: {exc}")


def _legacy_plugins_dir(config_dir: Path, legacy_config_dir: Path | None) -> Path | None:
    """Return the old plugins dir to clean, or None when it is the config dir itself."""
    if legacy_config_dir is None:
        return None
    legacy_plugins = legacy_config_dir.expanduser() / "plugins"
    if legacy_plugins.resolve(strict=False) == (config_dir / "plugins").resolve(strict=False):
        return None
    return legacy_plugins


def _is_repo_link(path: Path, generated_root: Path) -> bool:
    return path.is_symlink() and _is_relative_to(path.resolve(strict=False), generated_root)


def install(
    *,
    repo_root: Path = REPO_ROOT,
    config_dir: Path | None = None,
    legacy_config_dir: Path | None = None,
    force: bool = False,
    copy_mode: bool = False,
    plugins: list[str] | None = None,
) -> InstallReport:
    """Link (or copy with ``copy_mode=True``) generated plugins into ``config_dir``.

    A repo-owned link for the same plugin in ``legacy_config_dir`` is removed once the
    new link is in place, so an upgrade does not leave the plugin installed twice.
    """
    config_dir = (config_dir or default_config_dir()).expanduser()
    legacy_plugins = _legacy_plugins_dir(config_dir, legacy_config_dir)
    generated_root = (repo_root / ".antigravity" / "plugins").resolve(strict=False)
    report = InstallReport()
    try:
        plugin_dirs = _generated_plugins(repo_root, selected=plugins)
    except FileNotFoundError as exc:
        report.errors.append(str(exc))
        return report

    for src in plugin_dirs:
        dst = config_dir / "plugins" / src.name
        _link_one(src.resolve(), dst, force=force, copy_mode=copy_mode, report=report)
        installed_ok = (
            (dst.is_symlink() and dst.resolve(strict=False) == src.resolve())
            or _is_repo_copy(dst, generated_root)
        )
        if legacy_plugins is None or not installed_ok:
            continue
        old = legacy_plugins / src.name
        if _is_repo_link(old, generated_root):
            old.unlink()
            report.migrated += 1

    # Plugins removed or renamed since the old install have no new link to wait for.
    if report.ok and plugins is None and legacy_plugins is not None and legacy_plugins.is_dir():
        current = {src.name for src in plugin_dirs}
        for old in sorted(legacy_plugins.iterdir()):
            if old.name not in current and _is_repo_link(old, generated_root):
                old.unlink()
                report.migrated += 1
    return report


def _remove_repo_links(target_dir: Path, generated_root: Path, report: InstallReport) -> None:
    if not target_dir.is_dir():
        return
    for dst in sorted(target_dir.iterdir()):
        if _is_repo_link(dst, generated_root):
            dst.unlink()
            report.removed += 1
        elif _is_repo_copy(dst, generated_root):
            shutil.rmtree(dst)
            report.removed += 1
        else:
            report.skipped += 1


def uninstall(
    *,
    repo_root: Path = REPO_ROOT,
    config_dir: Path | None = None,
    legacy_config_dir: Path | None = None,
) -> InstallReport:
    config_dir = (config_dir or default_config_dir()).expanduser()
    legacy_plugins = _legacy_plugins_dir(config_dir, legacy_config_dir)
    generated_root = (repo_root / ".antigravity" / "plugins").resolve(strict=False)
    report = InstallReport()

    _remove_repo_links(config_dir / "plugins", generated_root, report)
    if legacy_plugins is not None:
        _remove_repo_links(legacy_plugins, generated_root, report)
    return report


def _print_report(action: str, config_dir: Path, report: InstallReport) -> None:
    print(
        f"{action}: config={config_dir} linked={report.linked} unchanged={report.unchanged} "
        f"removed={report.removed} migrated={report.migrated} skipped={report.skipped}"
    )
    for error in report.errors:
        print(f"error: {error}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "uninstall"))
    parser.add_argument("--config-dir", type=Path, default=None)
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--force", action="store_true", help="Replace conflicting symlinks only")
    parser.add_argument(
        "--copy",
        action="store_true",
        help="Copy plugin directories instead of symlinking (safe on Windows without Developer Mode)",
    )
    parser.add_argument(
        "--plugins",
        default=None,
        help="Comma-separated subset of plugin names to install (defaults to all generated plugins)",
    )
    args = parser.parse_args()

    config_dir = (args.config_dir or default_config_dir()).expanduser()
    # Only a default install can have used the old default, so leave the old
    # directory alone when the caller chose a config dir.
    uses_default = args.config_dir is None and not os.environ.get("ANTIGRAVITY_CONFIG_DIR")
    legacy_config_dir = default_legacy_config_dir() if uses_default else None
    selected = [p.strip() for p in args.plugins.split(",") if p.strip()] if args.plugins else None
    if args.action == "install":
        report = install(
            repo_root=args.repo_root,
            config_dir=config_dir,
            legacy_config_dir=legacy_config_dir,
            force=args.force,
            copy_mode=args.copy,
            plugins=selected,
        )
    else:
        report = uninstall(
            repo_root=args.repo_root,
            config_dir=config_dir,
            legacy_config_dir=legacy_config_dir,
        )
    _print_report(args.action, config_dir, report)
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

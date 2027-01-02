from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os

from roll.app.archive.photo_dates import guess_archive_month
from roll.messages import Normalize


@dataclass(frozen=True)
class RenameRule:
    folder: Path
    target: Path


@dataclass(frozen=True)
class NormalizationPlan:
    archive: Path
    rules: list[RenameRule]
    conflicts: list[str]

    @property
    def has_changes(self) -> bool:
        return bool(self.rules)

    @property
    def is_safe(self) -> bool:
        return not self.conflicts


def build_photo_normalization_plan(archive: Path) -> NormalizationPlan:
    rules: list[RenameRule] = []
    conflicts: list[str] = []

    for folder in sorted(
        (path for path in archive.iterdir() if path.is_dir() and path.name != ".roll"),
        key=lambda path: path.name.casefold(),
    ):
        guess = guess_archive_month(folder)
        if guess is None:
            continue

        target = archive / f"{guess.year:04d}" / f"{guess.month:02d}-01"
        if target.exists():
            conflicts.append(f"{Normalize.TARGET_ALREADY_EXISTS} {target}")
            continue

        rules.append(RenameRule(folder=folder, target=target))

    conflicts.extend(_detect_conflicts(rules))
    return NormalizationPlan(archive=archive, rules=rules, conflicts=conflicts)


def print_normalization_plan(plan: NormalizationPlan) -> list[str]:
    lines: list[str] = [Normalize.HEADER]
    if not plan.rules:
        lines.append(Normalize.ALREADY_NORMALIZED)
        return lines

    for rule in plan.rules:
        lines.append(f"⚠ {rule.folder.relative_to(plan.archive)}")
        lines.append(f"  → {rule.target.relative_to(plan.archive)}")

    return lines


def apply_normalization_plan(plan: NormalizationPlan) -> None:
    apply_normalization_plans([plan])


def apply_normalization_plans(plans: list[NormalizationPlan]) -> None:
    if any(not plan.is_safe for plan in plans):
        raise ValueError("Normalization plan has conflicts.")

    all_rules: list[tuple[Path, Path, Path]] = []
    for plan in plans:
        for index, rule in enumerate(plan.rules):
            temp_path = rule.folder.with_name(f".normalize-{index}-{rule.folder.name}")
            all_rules.append((rule.folder, temp_path, rule.target))

    if not all_rules:
        return

    renamed_to_temp: list[tuple[Path, Path, Path]] = []
    try:
        for source, temp_path, target in sorted(
            all_rules, key=lambda item: len(item[0].parts), reverse=True
        ):
            os.replace(source, temp_path)
            renamed_to_temp.append((source, temp_path, target))
        for _, _, target in all_rules:
            target.parent.mkdir(parents=True, exist_ok=True)
        for _, temp_path, target in all_rules:
            os.replace(temp_path, target)
    except Exception:
        for source, temp_path, _ in reversed(renamed_to_temp):
            if temp_path.exists() and not source.exists():
                os.replace(temp_path, source)
        raise


def _detect_conflicts(rules: list[RenameRule]) -> list[str]:
    conflicts: list[str] = []
    targets: dict[Path, Path] = {}
    sources = {rule.folder for rule in rules}

    for rule in rules:
        if rule.target.exists() and rule.target != rule.folder:
            conflicts.append(f"{Normalize.TARGET_ALREADY_EXISTS} {rule.target}")
        if rule.target in sources and rule.target != rule.folder:
            conflicts.append(f"{Normalize.TARGET_COLLIDES_WITH_SOURCE} {rule.target}")
        if rule.target in targets and targets[rule.target] != rule.folder:
            conflicts.append(f"{Normalize.DUPLICATE_TARGET} {rule.target}")
        targets[rule.target] = rule.folder

    return conflicts

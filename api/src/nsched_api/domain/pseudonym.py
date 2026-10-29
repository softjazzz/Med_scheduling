"""Pseudonyms for text sent to the model (S05-Q9, AC-12).

Names, employee numbers and forms of address derived from a name (小刘, 老刘,
刘老师, 刘姐, 刘哥, 刘护士, and the given name alone) become staff codes before any
text reaches the model. A form of address shared by several people becomes
``〔待确认人员：S001、S002〕`` without sending the ambiguous name. Larger sets use a
bounded candidate-group marker resolved only against the current ward index.
Replies are turned back: each staff code becomes ``name（code）``.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from nsched_api.db import Conn
from nsched_api.domain.config import load_staff

ENVELOPE = "nsched-event/v1"
ENVELOPE_ESCAPED = "nsched-event／v1"

_SURNAMES = (
    "欧阳 司马 上官 诸葛 东方 皇甫 尉迟 公孙 慕容 长孙 宇文 司徒 夏侯 令狐 端木 "
    "申屠 澹台 轩辕 呼延 南宫 西门 独孤 百里 东郭 万俟 钟离 闻人 太史 仲孙 赫连"
)
COMPOUND_SURNAMES = frozenset(_SURNAMES.split())
# Ordinary words that look like a form of address for some surname (小于 is "less
# than", 老师 is "teacher"); never treated as a person.
_WORDS = "小于 小时 老师 小计 老是 老实 小白 小数 小组 小康 老板 小心 小说 小区 老年 小班 小夜"
COMMON_WORDS = frozenset(_WORDS.split())
_CODE = re.compile(r"(?<![A-Za-z0-9])S\d{3,}(?![A-Za-z0-9])")
_ASCII = re.compile(r"^[A-Za-z0-9]+$")


def _bounded(token: str) -> str:
    """An ASCII token not glued to other letters or digits (E001 but not E0012)."""
    return rf"(?<![A-Za-z0-9]){re.escape(token)}(?![A-Za-z0-9])"


@dataclass(frozen=True)
class Person:
    code: str
    name: str
    employee_no: str | None = None


def split_name(name: str) -> tuple[str, str]:
    """(surname, given name); compound surnames are recognised."""
    if len(name) > 2 and name[:2] in COMPOUND_SURNAMES:
        return name[:2], name[2:]
    return name[:1], name[1:]


def addresses(name: str) -> set[str]:
    """Forms of address derived from a name."""
    surname, given = split_name(name)
    found = {f"小{surname}", f"老{surname}", f"{surname}老师", f"{surname}姐", f"{surname}哥"}
    found.add(f"{surname}护士")
    if len(given) >= 2:
        found.add(given)
    return found - COMMON_WORDS


class Pseudonymizer:
    def __init__(self, people: Iterable[Person]) -> None:
        people = [p for p in people if p.name]
        self.names = {p.code: p.name for p in people}
        self.employee_nos = {p.employee_no for p in people if p.employee_no}
        exact: dict[str, set[str]] = defaultdict(set)
        for p in people:
            exact[p.name].add(p.code)
            if p.employee_no:
                exact[p.employee_no].add(p.code)
        derived: dict[str, set[str]] = defaultdict(set)
        for p in people:
            for alias in addresses(p.name):
                derived[alias].add(p.code)
        candidates = derived | exact  # a full name takes precedence over derived addresses
        for p in people:
            candidates[p.code] = {p.code}
        self.mapping = {}
        self.candidate_groups: dict[str, frozenset[str]] = {}
        for alias, codes in candidates.items():
            if len(codes) == 1:
                marker = next(iter(codes))
            elif len(codes) <= 8:
                marker = f"〔待确认人员：{'、'.join(sorted(codes))}〕"
            else:
                canonical = json.dumps(sorted(codes), ensure_ascii=False, separators=(",", ":"))
                digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
                marker = f"〔待确认人员组：{digest}〕"
                self.candidate_groups[marker] = frozenset(codes)
            self.mapping[alias] = marker
        parts = []
        for token in sorted(self.mapping, key=len, reverse=True):
            parts.append(_bounded(token) if _ASCII.match(token) else re.escape(token))
        self._pattern = re.compile("|".join(parts)) if parts else None

    def outbound(self, text: str) -> str:
        """User text → model text: people become codes; envelopes are escaped."""
        text = text.replace(ENVELOPE, ENVELOPE_ESCAPED)
        if self._pattern is None:
            return text
        return self._pattern.sub(lambda m: self.mapping[m.group(0)], text)

    def inbound(self, text: str) -> str:
        """Model text → user text: known codes become ``name（code）``."""

        def restore(m: re.Match[str]) -> str:
            code = m.group(0)
            name = self.names.get(code)
            return f"{name}（{code}）" if name else code

        return _CODE.sub(restore, text)

    def restore(self, text: str) -> str:
        """Model-written text to be stored (rule names, reasons): codes become names."""
        return _CODE.sub(lambda m: self.names.get(m.group(0), m.group(0)), text)

    def leaks(self, text: str) -> list[str]:
        """Names or employee numbers of these people found in ``text`` (AC-13)."""
        found = {n for n in self.names.values() if n in text}
        found |= {e for e in self.employee_nos if re.search(_bounded(e), text)}
        return sorted(found)


def for_ward(conn: Conn, ward_id: uuid.UUID) -> Pseudonymizer:
    """Everyone who is or was on the ward's staff list."""
    rows = load_staff(conn, ward_id, include_archived=True)
    return Pseudonymizer(Person(r["code"], r["name"], r["employee_no"]) for r in rows)

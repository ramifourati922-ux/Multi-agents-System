"""Prompts live in prompts/*.md: a version line, a system part and a user part."""

import re
from functools import lru_cache
from string import Template

from pydantic import BaseModel

from settings import ROOT

PROMPT_DIR = ROOT / "prompts"


class Prompt(BaseModel):
    name: str
    version: str
    system: str
    user: str

    def messages(self, **values: object) -> list[dict[str, str]]:
        """`$name` placeholders. A missing value raises, so a prompt is never sent half filled."""
        text = {k: str(v) for k, v in values.items()}
        return [
            {"role": "system", "content": Template(self.system).substitute(text)},
            {"role": "user", "content": Template(self.user).substitute(text)},
        ]


@lru_cache
def load_prompt(name: str) -> Prompt:
    raw = (PROMPT_DIR / f"{name}.md").read_text("utf-8")
    match = re.fullmatch(
        r"---\s*\nversion:\s*(\S+)\s*\n---\s*\n## System\n(.*?)\n## User\n(.*)", raw, re.DOTALL
    )
    if not match:
        raise ValueError(f"prompts/{name}.md needs a version, '## System' and '## User'")
    version, system, user = match.groups()
    return Prompt(name=name, version=version, system=system.strip(), user=user.strip())


def prompt_versions() -> dict[str, str]:
    return {p.stem: load_prompt(p.stem).version for p in sorted(PROMPT_DIR.glob("*.md"))}

"""Prepare the desktop's generated resources in one interpreter."""

from scripts.agent_skills import PROJECT_ROOT, generate_catalog
from scripts.compile_translations import compile_translations


def prepare() -> None:
    generate_catalog()
    compile_translations(PROJECT_ROOT)


if __name__ == "__main__":
    prepare()

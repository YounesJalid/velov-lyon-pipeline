"""Point d'entrée ``velov-dashboard`` : lance ``streamlit run`` sur l'application."""

import sys
from pathlib import Path

# Par défaut : accessible uniquement depuis ce PC, et aucune statistique d'usage envoyée.
# Les options passées en ligne de commande restent prioritaires.
SAFE_DEFAULTS = {
    "--server.address": "localhost",
    "--browser.gatherUsageStats": "false",
}


def build_argv(user_args: list[str]) -> list[str]:
    app = Path(__file__).with_name("app.py")
    defaults = [
        item
        for flag, value in SAFE_DEFAULTS.items()
        if not any(arg.split("=")[0] == flag for arg in user_args)
        for item in (flag, value)
    ]
    return ["streamlit", "run", str(app), *defaults, *user_args]


def main() -> int:
    from streamlit.web import cli as stcli

    sys.argv = build_argv(sys.argv[1:])
    return stcli.main()


if __name__ == "__main__":
    sys.exit(main())

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values


class UserError(Exception):
    """An error whose message may be shown to the operator."""


def private_path(path: Path) -> None:
    if path.is_symlink():
        raise UserError("Private paths cannot be symbolic links.")
    if os.name == "posix" and path.exists() and path.stat().st_mode & 0o077:
        raise UserError("Set private directory permissions to 0700 and files to 0600.")


@dataclass
class Config:
    values: dict[str, str] = field(repr=False)

    def get(self, key: str, default: str = "") -> str:
        return self.values.get(key, default)

    def integer(self, key: str, default: int, low: int, high: int) -> int:
        try:
            value = int(self.get(key, str(default)))
        except ValueError:
            raise UserError(f"{key} must be an integer.") from None
        if not low <= value <= high:
            raise UserError(f"{key} must be between {low} and {high}.")
        return value

    def flag(self, key: str, default: bool = False) -> bool:
        value = self.get(key, str(default)).lower()
        if value not in {"true", "false", "1", "0", "yes", "no"}:
            raise UserError(f"{key} must be true or false.")
        return value in {"true", "1", "yes"}

    def ids(self, key: str) -> set[int]:
        try:
            return {int(value) for value in self.get(key).split(",") if value.strip()}
        except ValueError:
            raise UserError(f"{key} must contain comma-separated numeric chat IDs.") from None

    @property
    def state(self) -> Path:
        raw = Path(self.get("STATE_DIR", "state")).expanduser()
        private_path(raw)
        return raw.resolve()

    @property
    def session(self) -> Path:
        path = Path(self.get("TELEGRAM_SESSION", str(self.state / "telegram.session"))).expanduser()
        if path.suffix != ".session":
            path = path.with_name(path.name + ".session")
        private_path(path)
        for ending in ("-wal", "-shm", "-journal"):
            private_path(path.with_name(path.name + ending))
        return path.resolve()

    @classmethod
    def load(cls) -> "Config":
        env = Path(os.environ.get("GRAMHARBOR_ENV", ".env"))
        private_path(env)
        values = {key: value for key, value in dotenv_values(env, interpolate=False).items()
                  if value is not None}
        return cls(values | dict(os.environ))

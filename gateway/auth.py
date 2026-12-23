import hashlib
import secrets

from gateway.config import TeamConfig


def hash_key(key: str) -> str:
    # Plain SHA-256 is enough because keys are long and random, unlike passwords.
    return hashlib.sha256(key.encode()).hexdigest()


class Authenticator:
    def __init__(self, teams: dict[str, TeamConfig]) -> None:
        self._names = {team.key_sha256: name for name, team in teams.items()}

    def team_for(self, authorization: str) -> str | None:
        scheme, _, key = authorization.partition(" ")
        if scheme.lower() != "bearer":
            return None
        return self._names.get(hash_key(key.strip()))


if __name__ == "__main__":
    new_key = f"gw-{secrets.token_urlsafe(32)}"
    print(f"key (give to the team): {new_key}")
    print(f"key_sha256 (put in config/teams.yaml): {hash_key(new_key)}")

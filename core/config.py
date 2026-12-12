import json
import os
import sys

from core import storage
from core.paths import data_path
from core.validation import DEFAULT_HISTORY_SIZE, validate_config

CONFIG_PATH = data_path('docs_config.json')
READ_CONFIG_PATH = data_path('read_config.json')


def load_config():
    if not os.path.exists(CONFIG_PATH):
        config = {"default": "log", "aliases": {}}
        save_config(config)
        return config
    try:
        with open(CONFIG_PATH) as f:
            cfg = json.load(f)
        valid, msg = validate_config(cfg)
        if not valid:
            backup = storage.quarantine(CONFIG_PATH)
            print(f"Warning: Invalid config schema — {msg}. Moved it to {backup} and started fresh.", file=sys.stderr)
            cfg = {"default": "", "aliases": {}}
            save_config(cfg)
        return cfg
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        backup = storage.quarantine(CONFIG_PATH)
        print(f"Warning: Corrupt config at {CONFIG_PATH} — {e}. Moved it to {backup} and started fresh.",
              file=sys.stderr)
        config = {"default": "", "aliases": {}}
        save_config(config)
        return config
    except OSError as e:
        # Unreadable, not corrupt: leave the file alone and don't save over it
        # (an atomic save would succeed even where reading failed).
        print(f"Warning: Can't read {CONFIG_PATH} — {e}. Using an empty config for now; "
              "the file was left as it is.", file=sys.stderr)
        return {"default": "", "aliases": {}}


def save_config(config):
    storage.write_json(CONFIG_PATH, config)  # atomic, 0600 (A6)


def resolve_alias(config, alias):
    aliases = config.get("aliases", {})
    if alias in aliases:
        return aliases[alias]
    return None


def get_history_size(config):
    """Return the configured history_size, defaulting to DEFAULT_HISTORY_SIZE."""
    try:
        return int(config.get("history_size", DEFAULT_HISTORY_SIZE))
    except (ValueError, TypeError):
        return DEFAULT_HISTORY_SIZE


def load_read_config():
    if not os.path.exists(READ_CONFIG_PATH):
        cfg = {"default": "", "aliases": {}}
        save_read_config(cfg)
        return cfg
    try:
        with open(READ_CONFIG_PATH) as f:
            cfg = json.load(f)
        valid, msg = validate_config(cfg)
        if not valid:
            backup = storage.quarantine(READ_CONFIG_PATH)
            print(f"Warning: Invalid read config schema — {msg}. Moved it to {backup} and started fresh.", file=sys.stderr)
            cfg = {"default": "", "aliases": {}}
            save_read_config(cfg)
        return cfg
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        backup = storage.quarantine(READ_CONFIG_PATH)
        print(f"Warning: Corrupt read config at {READ_CONFIG_PATH} — {e}. Moved it to {backup} and started fresh.",
              file=sys.stderr)
        cfg = {"default": "", "aliases": {}}
        save_read_config(cfg)
        return cfg
    except OSError as e:
        # Unreadable, not corrupt: leave the file alone and don't save over it
        # (an atomic save would succeed even where reading failed).
        print(f"Warning: Can't read {READ_CONFIG_PATH} — {e}. Using an empty config for now; "
              "the file was left as it is.", file=sys.stderr)
        return {"default": "", "aliases": {}}


def save_read_config(config):
    storage.write_json(READ_CONFIG_PATH, config)  # atomic, 0600 (A6)


def resolve_read_alias(config, alias):
    aliases = config.get("aliases", {})
    return aliases.get(alias)


# ---- single-change updates (A7) ----
# Each takes the config file's lock, reloads it from disk, applies only its one
# change, saves, and refreshes the caller's in-memory `session` copy from the
# result, so another process's changes made since startup are kept.

def _update(read, mutate, session):
    path = READ_CONFIG_PATH if read else CONFIG_PATH
    load = load_read_config if read else load_config
    save = save_read_config if read else save_config
    with storage.locked(path):
        cfg = load()
        cfg.setdefault("aliases", {})
        result = mutate(cfg)
        if result is None:
            save(cfg)
    if session is not None and session is not cfg:
        session.clear()
        session.update(cfg)
    return result  # None = saved; otherwise the reason it was not


def add_alias(session, alias, doc_id, read=False):
    def mutate(cfg):
        if alias in cfg["aliases"]:
            return "exists"
        cfg["aliases"][alias] = doc_id
    return _update(read, mutate, session)


def remove_alias(session, alias, read=False):
    def mutate(cfg):
        cfg["aliases"].pop(alias, None)
        if cfg.get("default") == alias:
            cfg["default"] = next(iter(cfg["aliases"])) if cfg["aliases"] else ""
    return _update(read, mutate, session)


def alias_failure_message(reason, alias):
    """User-facing text for a reason returned by rename_alias/set_default.

    `alias` is the alias the reason is about: the new name for "exists", the
    old/target name for "gone".
    """
    if reason == "exists":
        return f"Alias '{alias}' already exists."
    if reason == "gone":
        return f"Alias '{alias}' no longer exists (removed in another session)."
    return f"Alias '{alias}' not found."


def rename_alias(session, old, new, read=False):
    fallback_id = session.get("aliases", {}).get(old) if session else None

    def mutate(cfg):
        aliases = cfg["aliases"]
        if new in aliases:
            return "exists"
        if old in aliases:
            aliases[new] = aliases.pop(old)
        elif aliases:  # other aliases remain: <old> was removed elsewhere
            return "gone"
        elif fallback_id is not None:  # file never written by this session
            aliases[new] = fallback_id
            cfg["default"] = session.get("default", "")  # nothing on disk to follow
        else:
            return "missing"
        if cfg.get("default") == old:
            cfg["default"] = new
    return _update(read, mutate, session)


def set_default(session, alias, read=False):
    def mutate(cfg):
        aliases = cfg["aliases"]
        if alias not in aliases and (aliases or alias not in session.get("aliases", {})):
            return "gone"
        cfg["default"] = alias
    return _update(read, mutate, session)


def set_history_size(session, value, read=False):
    def mutate(cfg):
        cfg["history_size"] = int(value)
    return _update(read, mutate, session)

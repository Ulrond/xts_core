#!/usr/bin/env python3
#** *****************************************************************************
# *
# * If not stated otherwise in this file or this component's LICENSE file the
# * following copyright and licenses apply:
# *
# * Copyright 2024 RDK Management
# *
# * Licensed under the Apache License, Version 2.0 (the "License");
# * you may not use this file except in compliance with the License.
# * You may obtain a copy of the License at
# *
# *
# http://www.apache.org/licenses/LICENSE-2.0
# *
# * Unless required by applicable law or agreed to in writing, software
# * distributed under the License is distributed on an "AS IS" BASIS,
# * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# * See the License for the specific language governing permissions and
# * limitations under the License.
# *
#* ******************************************************************************

"""
Alias management for XTS.

Commands:
  xts alias list [--check]
  xts alias clean [--yes]
  xts alias <path|url|dir> [--name <name>]
  xts alias add <path|url|dir> [--name <name>]
  xts alias remove <name>
  xts alias refresh <name>

Behavior:
- If a URL is provided:
    - download the .xts file
    - cache it under ~/.xts/cache/<filename>.xts
    - add an alias pointing to the cached local file
    - store the original URL for future refreshes
    - default alias name is filename without '.xts'
- If a file is provided:
    - cache it under ~/.xts/cache/<filename>.<hash>.xts
    - add an alias pointing to that file
    - store the original file path for future refreshes
    - default alias name is filename without '.xts'
- If a directory is provided:
    - add aliases for every '*.xts' file inside it
    - default alias name prefix is the directory name
    - if --name is provided, it becomes the prefix instead
    - aliases are created as '<prefix>/<filename_without_xts>'

Remove:
- `xts alias remove <name>` removes the alias mapping from aliases.json

Refresh:
- `xts alias refresh <name>` re-downloads or re-copies the file from its original source

Update check:
- Once a day, any xts command checks every alias: a file whose source has
  changed, any URL it lists under `sources:` (and, for an .xts URL, that
  file's own sources) whose content differs from when the alias was added
  or refreshed, and anything the alias's own top-level `check` command prints
  (for example skills it installed that have moved). It prints them on
  stderr and never changes the command's output or exit code.
  XTS_NO_UPDATE_CHECK=1 turns it off.
"""

import hashlib
import json
import shutil
import subprocess
import sys
import os
import time
from pathlib import Path
import requests
import yaml
from urllib.parse import urlparse

import yaml
try:
    from yaml import CSafeLoader as SafeLoader
except ImportError:
    from yaml import SafeLoader

try:
    from . import utils
except:
    from xts_core import utils

try:
    from .xts_arg_parser import XTSArgumentParser
except:
    from xts_core.xts_arg_parser import XTSArgumentParser

try:
    from .xts_format import check_compatible_text
except ImportError:
    from xts_core.xts_format import check_compatible_text

CACHE_DIR = os.path.expanduser("~/.xts/cache")
ALIAS_FILE = os.path.expanduser("~/.xts/aliases.json")
CHECK_INTERVAL = 24 * 60 * 60
CHECK_TIMEOUT = 30
MAX_SOURCE_DEPTH = 5

#: Names xts uses itself: its built-in commands, and the parser entry that
#: stands for every alias. An alias with one of these could never be run.
BUILTIN_NAMES = ("alias", "alias_name", "create", "demo", "migrate", "validate")


def check_alias_name(name: str) -> None:
    """Refuse an alias named after a built-in command.

    Raises:
        ValueError: The name is one xts uses itself.
    """
    if name in BUILTIN_NAMES:
        raise ValueError(f'"{name}" is the name of an xts built-in, so it cannot be an alias. '
                         'Choose another with --name <name>.')


def _get_cached_path(alias_info) -> str:
    """
    Extract cached path from alias info, handling both old and new formats.
    
    Args:
        alias_info: Either a string (old format) or dict with 'cached_path' key (new format)
    
    Returns:
        The cached file path
    """
    if isinstance(alias_info, dict):
        return alias_info.get("cached_path", "")
    return alias_info  # old format: just a string path


def _get_source(alias_info) -> str:
    """
    Extract source path from alias info, handling both old and new formats.
    
    Args:
        alias_info: Either a string (old format) or dict with 'source' key (new format)
    
    Returns:
        The source path/URL
    """
    if isinstance(alias_info, dict):
        return alias_info.get("source", alias_info.get("cached_path", "unknown"))
    return alias_info  # old format: just a string path


def ensure_dirs():
    """Ensure that the cache and alias directories exist.

    Creates the cache directory (`CACHE_DIR`) and the directory
    containing the alias file (`ALIAS_FILE`) if they do not already exist.
    """
    os.makedirs(CACHE_DIR, exist_ok=True)
    os.makedirs(os.path.dirname(ALIAS_FILE), exist_ok=True)

def _is_url(s: str) -> bool:
    """
    Return True if the string looks like an http(s) URL.
    """
    try:
        u = urlparse(s)
        return u.scheme in ("http", "https") and bool(u.netloc)
    except Exception:
        return False


def _strip_xts_suffix(name: str) -> str:
    """
    Remove a trailing '.xts' suffix from a filename.
    """
    return name[:-4] if name.endswith(".xts") else name


def _default_name_from_url(url: str) -> str:
    """
    Default alias name for a URL is the URL filename without '.xts'.
    """
    filename = Path(urlparse(url).path).name
    return _strip_xts_suffix(filename)


def _default_name_from_file(path: Path) -> str:
    """
    Default alias name for a file is the filename without '.xts'.
    """
    return _strip_xts_suffix(path.name)

def _cache_name_for_local_file(src: Path) -> str:
    """
    Produce a stable cache filename for a local file, avoiding collisions
    between same-basename files in different directories.
    """
    resolved = str(src.expanduser().resolve())
    h = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:10]

    # Keep readability: original basename + short hash + .xts
    if src.name.endswith(".xts"):
        base = src.name[:-4]
        return f"{base}.{h}.xts"
    return f"{src.name}.{h}.xts"

def check_runnable(text: str, source: str) -> None:
    """
    Raise ValueError when xts could not run any command from this text.

    This is looser than `xts validate`: a section xts ignores is allowed.
    """
    try:
        config = yaml.load(text, SafeLoader)
    except (yaml.YAMLError, ValueError) as exc:  # ValueError: a date that does not exist
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        problem = getattr(exc, "problem", None) or str(exc) or "cannot be parsed"
        raise ValueError(f"{source} is not valid YAML{where}: {problem}") from exc

    def count_commands(node, path: tuple, strict: bool) -> int:
        # Read the way yaml_runner reads the file: it skips `description`, a
        # map with a `command` key is a command and any other map is a group.
        # Every entry of a group it keeps must be a map, or it stops every
        # command in the file.
        if "command" in node:
            command, name = node["command"], " ".join(path)
            if not command:
                raise ValueError(f'{source}: the command of "{name}" is empty')
            lines = command if isinstance(command, list) else [command]
            if not all(isinstance(line, str) for line in lines):
                raise ValueError(f'{source}: the command of "{name}" must be text '
                                 "or a list of text")
            params = node.get("params")
            if params and not isinstance(params, dict):
                raise ValueError(f'{source}: the params of "{name}" must be a map')
            return 1
        total = 0
        for key, child in node.items():
            if key == "description":
                continue
            if key == "":
                raise ValueError(f'{source}: a command or group in "{" ".join(path)}" has no name')
            if not isinstance(key, str):
                # YAML reads 1 or true as a number or a boolean, which argparse cannot use
                raise ValueError(f'{source}: "{" ".join((*path, str(key)))}" needs a name in '
                                 'quotes, such as "1"')
            if isinstance(child, dict):
                total += count_commands(child, (*path, str(key)), strict)
            elif strict:
                raise ValueError(f'{source}: "{" ".join((*path, str(key)))}" must be '
                                 "a command or a group")
        return total

    def section_commands(name, section) -> int:
        # A top-level section with no `command` key in it is dropped whole,
        # so nothing inside it is read; any other section is read strictly.
        if name == "description" or not has_command_key(section):
            return 0
        if not isinstance(name, str):
            raise ValueError(f'{source}: "{name}" needs a name in quotes, such as "1"')
        return count_commands(section, (str(name),), strict=True)

    def has_command_key(node) -> bool:
        # xts keeps a section that has a `command` key anywhere in it
        return isinstance(node, dict) and (
            "command" in node or any(has_command_key(child) for child in node.values()))

    if not isinstance(config, dict) or not sum(
            section_commands(name, section) for name, section in config.items()):
        raise ValueError(f"{source} has no commands")


def _check_file(path: Path) -> None:
    """Raise ValueError when a local file could not be run."""
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path} is not a UTF-8 text file") from exc
    check_runnable(text, str(path))


def fetch_url_to_cache(url):
    """Fetch a remote .xts file and store it in the cache.

    If the URL has been cached before, returns the existing cached file path.
    Otherwise, fetches the content from the URL, stores it in the cache,
    and then returns the cached path.

    Args:
        url: The remote URL pointing to a .xts file.

    Returns:
        The filesystem path to the cached .xts file.
    """
    ensure_dirs()
    filename = Path(urlparse(url).path).name
    if not filename:
        raise ValueError(f"URL does not contain a filename: {url}")
    
    cached_path = os.path.join(CACHE_DIR, filename)
    
    print(f"Fetching remote .xts config from: {url}")
    r = requests.get(url)
    r.raise_for_status()
    check_runnable(r.text, url)  # before it replaces a working copy
    # Refuse a file this xts cannot run before it replaces the cached copy.
    check_compatible_text(r.text, url)

    with open(cached_path, "w", encoding="utf-8") as f:
        f.write(r.text)

    return cached_path

def cache_local_file_to_cache(src: Path) -> str:
    """
    Copy a local .xts file into the cache and return the cached path.

    This refreshes (overwrites) the cached file whenever called.
    """
    ensure_dirs()

    src = src.expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Local file not found: {src}")
    _check_file(src)  # before it replaces a working copy
    # Refuse a file this xts cannot run before it replaces the cached copy.
    check_compatible_text(src.read_text(encoding="utf-8", errors="replace"), str(src))

    cache_name = _cache_name_for_local_file(src)
    dst = Path(CACHE_DIR) / cache_name

    shutil.copy2(src, dst)  # overwrite to refresh
    return str(dst)

def load_aliases() -> dict:
    """
    Load aliases from ~/.xts/aliases.json.

    Returns:
        dict: {alias_name: {"cached_path": str, "source": str}}
              For backwards compatibility, old format {alias_name: path_string}
              is automatically migrated to new format.
    """
    ensure_dirs()
    if not os.path.exists(ALIAS_FILE):
        return {}
    with open(ALIAS_FILE, encoding="utf-8") as f:
        aliases = json.load(f)
    
    # Migrate old format to new format
    needs_migration = False
    for name, value in list(aliases.items()):
        if isinstance(value, str):
            # Old format: migrate to new format
            # For migrated aliases, source is same as cached_path (unknown original)
            aliases[name] = {
                "cached_path": value,
                "source": value
            }
            needs_migration = True
    
    if needs_migration:
        save_aliases(aliases)
    
    return aliases


def save_aliases(aliases: dict) -> None:
    """
    Save aliases to ~/.xts/aliases.json.
    """
    ensure_dirs()
    with open(ALIAS_FILE, "w", encoding="utf-8") as f:
        json.dump(aliases, f, indent=2, sort_keys=True)

def add_alias(name: str, cached_path: str, source: str) -> None:
    """
    Add or update an alias mapping.

    Args:
        name (str): Alias name.
        cached_path (str): Local cached .xts path the alias points to.
        source (str): Original source (URL or file path) of the alias.

    Raises:
        ValueError: The name is one xts uses itself.
    """
    check_alias_name(name)
    aliases = load_aliases()
    aliases[name] = {
        "cached_path": cached_path,
        "source": source
    }
    try:
        with open(cached_path, encoding="utf-8", errors="replace") as f:
            sources = snapshot_sources(f.read())
    except OSError:
        sources = {}
    if sources:
        aliases[name]["sources"] = sources
    save_aliases(aliases)


def _declared_sources(xts_text: str) -> list[str]:
    """The URLs an .xts file lists under its top-level `sources:`."""
    try:
        data = yaml.safe_load(xts_text)
    except (yaml.YAMLError, ValueError):  # ValueError: a bad date such as 2026-13-45
        return []
    declared = data.get("sources") if isinstance(data, dict) else None
    if not isinstance(declared, list):
        return []
    return [url for url in declared if isinstance(url, str) and _is_url(url)]


def snapshot_sources(xts_text: str) -> dict:
    """
    Hash every URL an .xts file declares under `sources:`.

    A source that is itself an .xts file is followed into its own
    `sources:`, so the whole tree is covered; each URL is fetched once,
    and the walk stops MAX_SOURCE_DEPTH files deep.

    Returns:
        dict: {url: sha256 of its content, or None when it can't be reached}.
    """
    found = {}
    pending = [(url, 1) for url in _declared_sources(xts_text)]
    while pending:
        url, depth = pending.pop(0)
        if url in found:
            continue
        try:
            response = requests.get(url, timeout=10)
            response.raise_for_status()
        except requests.RequestException:
            found[url] = None
            continue
        found[url] = hashlib.sha256(response.content).hexdigest()
        if depth < MAX_SOURCE_DEPTH and urlparse(url).path.endswith(".xts"):
            text = response.content.decode("utf-8", "replace")
            pending.extend((child, depth + 1) for child in _declared_sources(text))
    return found


def sources_state(alias_info) -> dict:
    """
    Compare an alias's sources now with when it was added or refreshed.

    Returns:
        dict: {url: 'changed', 'new' or 'unreachable'} for each source that
        is not as recorded; an unreachable one is never counted as current.
    """
    recorded = alias_info.get("sources", {}) if isinstance(alias_info, dict) else {}
    try:
        with open(_get_cached_path(alias_info), encoding="utf-8", errors="replace") as f:
            current = snapshot_sources(f.read())
    except OSError:
        return {}
    states = {}
    for url, digest in current.items():
        if digest is None:
            states[url] = "unreachable"
        elif url not in recorded:
            states[url] = "new"
        elif recorded[url] != digest:
            states[url] = "changed"
    return states


def alias_state(alias_info, check_url: bool = False) -> str:
    """
    Compare an alias's cached copy with its source.

    Args:
        alias_info: The alias's entry from load_aliases().
        check_url (bool): Download a URL source to compare it.

    Returns:
        str: 'up to date', 'changed', 'missing', 'unreadable', 'unreachable',
             or '' when there is nothing to compare.
    """
    source, cached = _get_source(alias_info), Path(_get_cached_path(alias_info))
    if source == str(cached):
        return "" if _readable(cached) == "ok" else _readable(cached)  # source unknown
    cached_state = _readable(cached)
    if cached_state != "ok":
        return cached_state
    if not _is_url(source):
        try:
            same = Path(source).read_bytes() == cached.read_bytes()
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
            return "missing"
        except OSError:
            return "unreadable"  # it may come back, so clean must not remove it
        return "up to date" if same else "changed"
    if not check_url:
        return ""
    try:
        response = requests.get(source, timeout=10)
        response.raise_for_status()
    except requests.RequestException:
        return "unreachable"
    try:
        same = response.text.encode("utf-8") == cached.read_bytes()
    except OSError:
        return "unreadable"
    return "up to date" if same else "changed"


def _readable(path: Path) -> str:
    """Return 'ok', 'missing' or 'unreadable' for a cached copy."""
    try:
        with open(path, "rb"):
            return "ok"
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        return "missing"
    except OSError:
        return "unreadable"


def list_aliases(check_urls: bool = False) -> None:
    """Print every alias and its source, marking the ones that need attention."""
    aliases = load_aliases()
    if not aliases:
        utils.warning('No aliases added')
    for k, v in sorted(aliases.items()):
        state = alias_state(v, check_urls)
        if state == "up to date" and not check_urls:
            state = ""
        mark = f" [bold]({state})[/bold]" if state else ""
        utils.info(f"[bold]{k}[/bold]{mark} [default]->[/default] {_get_source(v)}")
        if check_urls:
            for url, source_state in sources_state(v).items():
                utils.info(f"  {url} ({source_state})")
            for line in run_alias_check(v):
                utils.info(f"  {line}")


def run_alias_check(alias_info) -> list[str]:
    """
    Run an alias's own top-level `check` command.

    An .xts file may define a top-level `check` command that prints one line
    for each thing that needs updating and nothing when all is current. It
    is an ordinary command, so `xts <alias> check` runs it by hand too.

    Returns:
        list[str]: The lines it printed; none when it has no check, or the
        check failed, timed out or could not run (offline must stay quiet).
    """
    try:
        with open(_get_cached_path(alias_info), encoding="utf-8", errors="replace") as f:
            data = yaml.safe_load(f)
    except (OSError, yaml.YAMLError, ValueError):  # ValueError: a bad date such as 2026-13-45
        return []
    section = data.get("check") if isinstance(data, dict) else None
    command = section.get("command") if isinstance(section, dict) else None
    if isinstance(command, list):
        command = "\n".join(str(line) for line in command)
    if not isinstance(command, str):
        return []
    try:
        result = subprocess.run(["bash", "-c", command], capture_output=True, text=True,
                                timeout=CHECK_TIMEOUT, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def updates_needed() -> list[str]:
    """Everything every alias says needs updating, one line each, naming the alias."""
    lines = []
    for name, info in sorted(load_aliases().items()):
        if alias_state(info, check_url=True) == "changed":
            lines.append(f"{name}: its file has changed. Run: xts alias refresh {name}")
        for url, state in sources_state(info).items():
            if state != "unreachable":  # offline must stay quiet
                lines.append(f"{name}: {url} has {'changed' if state == 'changed' else 'been added'}. "
                             f"Run: xts alias refresh {name}")
        lines.extend(f"{name}: {line}" for line in run_alias_check(info))
    return lines


def _update_check_path() -> str:
    """When the update check last ran; beside the alias file, so it moves with it."""
    return os.path.join(os.path.dirname(ALIAS_FILE), "update_check.json")


def update_notice(now: float | None = None) -> None:
    """
    Once a day, print on stderr what the aliases say needs updating.

    Never raises and never writes to stdout, so it cannot change a command's
    output or exit code. XTS_NO_UPDATE_CHECK=1 turns it off.
    """
    if os.getenv("XTS_NO_UPDATE_CHECK") or os.getenv("_XTS_COMPLETE"):
        return
    now = time.time() if now is None else now
    check_file = _update_check_path()
    try:
        with open(check_file, encoding="utf-8") as f:
            last = json.load(f).get("time", 0)
    except (OSError, ValueError, AttributeError):
        last = 0
    if now - last < CHECK_INTERVAL:
        return
    try:
        # record the attempt first, so a slow or failing check runs once a day, not every command
        os.makedirs(os.path.dirname(check_file), exist_ok=True)
        with open(check_file, "w", encoding="utf-8") as f:
            json.dump({"time": now}, f)
        lines = updates_needed()
    except Exception as e:  # the notice must never break the command it rides on
        utils.debug(f"update check failed: {e}")
        return
    if lines:
        print("xts: updates available (checked once a day; xts alias list --check shows them again):",
              file=sys.stderr)
        for line in lines:
            print(f"  {line}", file=sys.stderr)


def clean_aliases(assume_yes: bool = False) -> int:
    """
    Remove the aliases whose local source or cached file is missing.

    Returns:
        int: 0 when nothing is left to clean, 1 when the user said no.
    """
    missing = {name: info for name, info in sorted(load_aliases().items())
               if alias_state(info) == "missing"}
    if not missing:
        print("No aliases to clean")
        return 0
    print("These aliases have a missing file:")
    for name, info in missing.items():
        print(f"  {name} -> {_get_source(info)}")
    if not assume_yes:
        try:
            answer = input("Remove them? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Nothing removed. Use --yes to remove them without asking.")
            return 1
    # Only what was shown, and only if it is still as shown: the file may
    # have come back, or the name been added again, while xts waited.
    current = load_aliases()
    for name, info in missing.items():
        if (current.get(name) == info and alias_state(info) == "missing"
                and remove_alias(name, expected=info)):
            print(f"Removed alias: {name}")
    return 0


def remove_alias(name: str, expected=None) -> bool:
    """
    Remove an alias if it exists.

    Args:
        name (str): The alias to remove.
        expected: When given, remove it only if its entry is still this one.
    """
    aliases = load_aliases()

    if name not in aliases or (expected is not None and aliases[name] != expected):
        return False
    
    alias_info = aliases[name]
    cached_path = _get_cached_path(alias_info)
    del aliases[name] 
    save_aliases(aliases)

    # two names for the same file share one cached copy
    if any(_get_cached_path(other) == cached_path for other in aliases.values()):
        return True

    # remove cached file if it's inside ~/.xts/cache
    try:
        cache_root = Path(CACHE_DIR).expanduser().resolve()
        target = Path(cached_path).expanduser().resolve()
        if cache_root in target.parents and target.is_file():
            target.unlink()
    except Exception:
        # don't fail alias removal due to cache cleanup issues
        pass

    return True 


def resolve_alias_to_xts_path(alias_name: str) -> str | None:
    """
    Resolve an alias name to a local .xts file path.

    Args:
        alias_name (str): Alias name to resolve.

    Returns:
        str | None: Local path if found, else None.
    """
    aliases = load_aliases()
    alias_info = aliases.get(alias_name)
    if alias_info is None:
        return None
    return _get_cached_path(alias_info)


def _module_file(folder: Path, name: str | None) -> Path | None:
    """Return the one .xts file a folder stands for, or None.

    A repo keeps its file in its root or in an ``xts/`` folder. With a
    name, ``<name>.xts`` there is the file; otherwise a folder holding
    exactly one .xts file stands for it. Several unrelated files return
    None, and each is added as ``<prefix>/<file>``.
    """
    places = (folder, folder / "xts")
    if name:
        for place in places:
            candidate = place / f"{name}.xts"
            if candidate.is_file():
                return candidate
    for place in places:
        found = sorted(place.glob("*.xts"))
        if found:
            return found[0] if len(found) == 1 else None
    return None


def resolve_alias_source_dir(alias_name: str) -> str | None:
    """Return the folder of the local file an alias was added from.

    None when the alias came from a URL or its source file is gone.
    Commands get it as ``XTS_FILE_DIR`` so they can use files that sit
    beside their .xts file.
    """
    alias_info = load_aliases().get(alias_name)
    if alias_info is None:
        return None
    source = _get_source(alias_info)
    if _is_url(source) or not os.path.isfile(source) or source == _get_cached_path(alias_info):
        return None
    return os.path.dirname(os.path.abspath(source))


def add_alias_from_input(input_value: str, name: str | None) -> list[tuple[str, str]]:
    """
    Add alias(es) from a URL, file path, or directory.

    Returns:
        list[tuple[str, str]]: List of (alias_name, resolved_path) entries added.
    """
    added: list[tuple[str, str]] = []

    # URL case
    if _is_url(input_value):
        alias_name = name or _default_name_from_url(input_value)
        check_alias_name(alias_name)
        cached = fetch_url_to_cache(input_value)
        add_alias(alias_name, cached, input_value)  # source is the URL
        added.append((alias_name, cached))
        return added

    p = Path(input_value).expanduser()

    # File case
    if p.is_file():
        alias_name = name or _default_name_from_file(p)
        check_alias_name(alias_name)
        cached = cache_local_file_to_cache(p)
        source = str(p.resolve())  # source is the resolved file path
        add_alias(alias_name, cached, source)
        added.append((alias_name, cached))
        return added

    # Directory case
    if p.is_dir():
        single = _module_file(p, name)
        if single is not None:
            alias_name = name or _default_name_from_file(single)
            check_alias_name(alias_name)
            _check_file(single)
            check_compatible_text(single.read_text(encoding="utf-8", errors="replace"), str(single.resolve()))
            cached = cache_local_file_to_cache(single)
            add_alias(alias_name, cached, str(single.resolve()))
            added.append((alias_name, cached))
            return added

        xts_files = sorted(p.glob("*.xts")) or sorted((p / "xts").glob("*.xts"))
        if not xts_files:
            raise FileNotFoundError(f"No .xts files found in directory: {p} (or its xts/ folder)")

        # Path('.').name is empty, so name the folder from its full path.
        prefix = name or p.resolve().name

        # Check every file first, so a refused file adds none of them.
        for f in xts_files:
            check_compatible_text(f.read_text(encoding="utf-8", errors="replace"), str(f.resolve()))

        for f in xts_files:  # check them all first, so a bad one adds none
            _check_file(f)

        for f in xts_files:
            base = _default_name_from_file(f)
            alias_name = f"{prefix}/{base}"
            cached = cache_local_file_to_cache(f)
            source = str(f.resolve())  # source is the resolved file path
            add_alias(alias_name, cached, source)
            added.append((alias_name, cached))

        return added

    raise FileNotFoundError(f"Not a url, file, or directory: {input_value}")


def refresh_alias(alias_name: str) -> tuple[str, str]:
    """
    Refresh an alias by re-fetching or re-copying from the original source.

    Args:
        alias_name (str): Name of the alias to refresh.

    Returns:
        tuple[str, str]: (alias_name, new_cached_path)

    Raises:
        ValueError: If the alias doesn't exist or was migrated from old format.
        FileNotFoundError: If the source file/directory no longer exists.
    """
    aliases = load_aliases()
    
    if alias_name not in aliases:
        raise ValueError(f"Alias not found: {alias_name}")
    
    alias_info = aliases[alias_name]
    if not isinstance(alias_info, dict):
        raise ValueError(f"Cannot refresh alias '{alias_name}': missing source information")
    
    source = alias_info.get("source")
    cached = alias_info.get("cached_path")
    
    if not source:
        raise ValueError(f"Cannot refresh alias '{alias_name}': no source information available")
    
    # Check if this is a migrated alias (source == cached_path means unknown original)
    if source == cached:
        raise ValueError(
            f"Cannot refresh alias '{alias_name}': original source unknown (migrated from old format). "
            f"Remove and re-add the alias to enable refresh."
        )
    
    # Determine if source is a URL or local path
    if _is_url(source):
        # Re-fetch from URL
        cached = fetch_url_to_cache(source)
        add_alias(alias_name, cached, source)
        return (alias_name, cached)
    else:
        # Re-copy from local file
        p = Path(source).expanduser()
        if not p.is_file():
            raise FileNotFoundError(f"Source file not found: {source}")
        cached = cache_local_file_to_cache(p)
        add_alias(alias_name, cached, source)
        return (alias_name, cached)

def setup_alias_parser(parser:XTSArgumentParser):
    subparsers = parser.add_subparsers(dest='alias_action')
    list_parser = subparsers.add_parser('list',
                                        help='List all aliases, marking changed and missing files.')
    list_parser.add_argument('--check',
                             action='store_true',
                             help="Also check aliases added from a URL, and run each alias's check command.")
    clean_parser = subparsers.add_parser('clean', help='Remove aliases whose file is missing.')
    clean_parser.add_argument('--yes',
                              action='store_true',
                              help='Remove them without asking.')
    remove_parser = subparsers.add_parser('remove', aliases=['rm'], help='Remove an alias.')
    remove_parser.add_argument('alias',
                                action='store',
                                help='Alias to remove.',
                                default=None,
                                choices=list(load_aliases().keys()))
    refresh_parser = subparsers.add_parser('refresh', help='Refresh an alias from its original source.')
    refresh_parser.add_argument('alias',
                              action='store',
                              help='Alias to refresh.',
                              default=None,
                              metavar='ALIAS_NAME')
    add_parser = subparsers.add_parser('add', help='Add an alias of an xts file URI.')
    add_parser.add_argument('path',
                             action='store',
                             metavar='URI',
                             default=None,
                             help='URI of xts file to add.')
    add_parser.add_argument('source',
                             nargs='?',
                             metavar='SOURCE',
                             help='With two arguments, the first is the alias name '
                                  'and this is the file, folder or URL (xts 2.0 form).')
    add_parser.add_argument('--name',
                              action='store',
                              help='Name to use for alias')

def run_alias_builtin(alias_parser) -> int:
    """
    Built-in alias CLI.

    Supported:
      xts alias list [--check]
      xts alias clean [--yes]
      xts alias help
      xts alias remove <name>
      xts alias refresh <name>
      xts alias add <path|url|dir> [--name <name>]
      xts alias add <name> <path|url|dir>

    Notes:
    - A directory holding one .xts file (in it or its xts/ folder), or
      <name>.xts there, adds that file as <name>; otherwise every *.xts
      file is added as <prefix>/<file>.
    """
    if len(sys.argv) < 3:
        alias_parser.print_help()
        raise SystemExit(0)
    args_dict = vars(alias_parser.parse_args(sys.argv[2:]))
    action = args_dict.get('alias_action')
    match action:
        case 'list':
            list_aliases(args_dict.get('check', False))
            return 0

        case 'clean':
            return clean_aliases(args_dict.get('yes', False))
    
        case'remove'|'rm':
            if remove_alias(args_dict.get('alias')):
                print(f"Removed alias: {args_dict.get('alias')}")
                return 0
            print(f"Alias not found: {args_dict.get('alias')}")
            return 2

        case 'refresh':
            try:
                name, cached_path = refresh_alias(args_dict.get('alias'))
                print(f"Refreshed alias: {name} -> {cached_path}")
                return 0
            except (ValueError, FileNotFoundError) as e:
                utils.error(str(e))
                return 2
            except Exception as e:
                utils.error(f"Failed to refresh alias: {str(e)}")
                return 2

        case 'add':
            input_value = args_dict.get('path')
            if not input_value:
                alias_parser.print_help()
                return 2
            if args_dict.get('source'):
                if args_dict.get('name'):
                    alias_parser.error('give the name once: "add <name> <source>" or "add <source> --name <name>"')
                args_dict['name'], input_value = input_value, args_dict['source']

            try:
                added = add_alias_from_input(input_value, args_dict.get('name',None))
            except (FileNotFoundError, ValueError) as e:
                sys.stderr.write(f"error: {e}\n")
                return 2
            except Exception as e:
                utils.error(f"Failed to add alias: {str(e)}")
                return 2
    
            for k, v in added:
                print(f"{k} -> {v}")
            return 0

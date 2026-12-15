
<div align="center">
  <img src="docs/images/XTS_Logo_250.png" alt="XTS Logo"/>
</div>


# XTS Core

**eXtendable Task Syntax (XTS)**

XTS is a flexible, declarative command orchestration system for embedded and developer workflows. It replaces ad-hoc scripts with structured, reusable, and readable command definitions written in YAML, making complex command workflows consistent, discoverable, and easy to maintain.

New to testing in RDK? Start with [Testing from the bottom up](https://github.com/rdkcentral/xts_core/wiki/Testing-from-the-bottom-up): the test levels, the tools, xts as one handle for every brick, and how an assistant writes the test plan and suites with you.

---

## Table of Contents

- [Why XTS?](#why-xts)
- [Features](#features)
- [Use Cases](#use-cases)
- [Installation](#installation)
- [Alias Management & Usage](#alias-management--usage)
- [Example .xts File](#example-xts-file)
- [Using xts with AI agents](#using-xts-with-ai-agents)
- [Contributing](#contributing)
- [License](#license)

---

## Why XTS?

- **Unified Command Interface:** One consistent way to run test, build, and utility commands.
- **Human-Readable YAML:** Easy to define, review, and update command logic.
- **Discoverable & Structured:** No need to memorize scripts—`xts <alias> --help` shows all available commands for an alias.
- **Extensible:** Add new commands or workflows by editing or adding `.xts` files and managing aliases.
- **Reduces Errors:** Encourages reuse of tested command patterns, reducing manual mistakes.

## Features

- **Alias-Only Usage:** All XTS command execution is routed through an alias. Direct discovery of .xts files in the current directory is no longer supported.
- **Declarative YAML Configuration:** Define commands in portable, version-controlled `.xts` files.
- **Command Grouping:** Organize commands into logical sections (e.g., `run`, `build`).
- **CLI Access:** Use `xts <alias> <group> <command>` to execute defined commands directly.
- **Plugin Support:** Extend XTS with Python plugins (see `src/xts_core/plugins`).
- **Resource Awareness:** Integrates with external tools (e.g., Allocator Client) for hardware resource management.
- **Linux Support:** Designed for Linux environments (Python 3.10+ required).

## Use Cases

- **Embedded Testing:** Run hardware/software tests across devices or setups.
- **Build Automation:** Standardize how code is compiled or packaged.
- **System Utilities:** Automate setup tasks like logging, flashing, or cleanup routines.
- **Developer Workflows:** Save time with shortcuts for repetitive development commands.

## Installation

### Requirements
- Python 3.10 or above
- Linux OS

### Install Steps
```sh
pip install git+https://github.com/rdkcentral/xts_core.git@master
xts-install
```
After installation, the `xts` binary is placed in `$HOME/.xts/bin/`. Add this to your PATH:
```sh
export PATH="$HOME/.xts/bin:$PATH"
```
To make this permanent:
```sh
echo 'export PATH="$HOME/.xts/bin:$PATH"' >> ~/.bashrc
```

## Alias Management & Usage

All XTS usage is now via **aliases**. You must add an alias for each .xts file (local or remote) you want to use. Direct usage of .xts files in the current directory is not supported.

### Adding Aliases

- **From a local file:**
  ```sh
  xts alias /path/to/yourfile.xts [--name myalias]
  # or
  xts alias add /path/to/yourfile.xts [--name myalias]
  ```
- **From a remote URL:**
  ```sh
  xts alias https://example.com/yourfile.xts [--name myalias]
  # or
  xts alias add https://example.com/yourfile.xts [--name myalias]
  ```
- **From a directory (adds all .xts files in the directory):**
  ```sh
  xts alias /path/to/dir/ [--name prefix]
  # aliases will be named as prefix/filename
  ```

### Listing Aliases

```sh
xts alias list
```

An alias whose local file has been edited is marked `(changed)`, and one whose file has gone is marked `(missing)`. Running a changed alias prints a warning and uses the copy you added. Add `--check` to also check aliases added from a URL.

### Knowing When an Alias Is Out of Date

An alias runs the copy of its `.xts` file you added. The file can change after that, and so can anything it pulls in: a skill, a script, another `.xts`. xts checks all of these for you **once a day**, the first time you run any xts command, and tells you in one short message:

```text
$ xts alias list
xts: updates available (checked once a day; xts alias list --check shows them again):
  core: https://raw.githubusercontent.com/rdkcentral/xts_core/develop/skills/xts/SKILL.md has changed. Run: xts alias refresh core
  core: xts has moved 1a2b3c4 → 4d5e6f7. Run: xts core skills update
...
```

It checks three things for every alias:

```mermaid
flowchart TD
    A["Your alias<br/>(core)"] --> F["1. Its .xts file<br/>has the file at its URL or path changed?"]
    A --> S["2. Its sources:<br/>has any URL it lists changed?"]
    S --> X["another .xts in sources:<br/>its own sources are checked too"]
    A --> C["3. Its check command<br/>anything it says needs updating"]
```

1. **The `.xts` file itself.** Is the file at the URL or path you added it from still the same?
2. **Its `sources:`.** Every URL the file lists under `sources:` is fingerprinted when you add or refresh the alias, and compared once a day. If a source is itself an `.xts` file, its own `sources:` are checked too, so the whole tree is covered.
3. **Its `check` command.** If the file has a top-level `check` command, xts runs it, and anything it prints is shown. Use it for state only the alias knows, such as which skills it installed and whether they have moved. You can run it yourself, too: `xts <alias> check`.

```yaml
sources:                       # what this file depends on: any URL, a file or a folder
  - https://raw.githubusercontent.com/rdkcentral/xts_core/develop/skills/xts/SKILL.md
  - https://api.github.com/repos/rdkcentral/ut-raft/contents/skills/ut-raft?ref=develop
check:
  description: Say what needs updating; print nothing when all is current
  command: ./check-skills.sh
```

A GitHub folder is watched through its API URL (`https://api.github.com/repos/<owner>/<repo>/contents/<folder>?ref=<branch>`), which changes whenever any file in it does.

The message goes to stderr, so it never changes a command's output or exit code. When you are offline, or a check fails, it stays quiet. `xts alias list --check` shows the same at any time, including sources it could not reach. Set `XTS_NO_UPDATE_CHECK=1` to turn the daily check off.

### Removing Aliases with Missing Files
```bash
xts alias clean        # lists them, then asks
xts alias clean --yes  # does not ask
```

### Removing an Alias

```sh
xts alias remove myalias
```

### Refreshing an Alias (re-download or re-copy from original source)

```sh
xts alias refresh myalias
```

### Using an Alias to Run Commands

Once an alias is added, use it as the first argument to XTS:

```sh
xts myalias <group> <command> [args...]
# Example (if your .xts file has a 'run' group and 'hello_world' command):
xts myalias run hello_world
```

To see available commands for an alias:
```sh
xts myalias --help
```

### Validate an .xts File

Use the built-in validator to check YAML syntax for an `.xts` file without running it:

```sh
xts validate /path/to/file.xts
```

This command reports syntax errors clearly and exits with code `0` for valid files or `1` for invalid files.
### Interactive Demo

A new interactive demo command is available to guide first-time users through alias setup and execution:

```sh
xts demo
```

It will add a sample alias from `examples/hello_world.xts`, list the alias, and execute the example `hello_world` command.

## Example .xts File

```yaml
run:
  hello_world:
    command: echo "hello world"
    description: Print hello world in stdout
  echo_passthrough:
    description: Print all arguments passed after echo_passthrough.
    command: echo $@
    params:
      passthrough: true
  example:
    description: Example of how nested commands work.
    nested:
      description: Run the nested command.
      command: echo "This is the nested command"
    list:
      description: Run a list of commands
      command:
        - echo "These"
        - echo "are"
        - echo "separate"
        - echo "echoes"
    list_passthrough:
      description: Run each command listed, substituting the extra args in.
      command:
        - echo "echo 1"
        - echo "$@"
        - echo "echo 2"
        - echo "$@"
      params:
        passthrough: true
```

## Using xts with AI agents

The repository ships an agent skill, [skills/xts/SKILL.md](skills/xts/SKILL.md), that teaches AI coding agents how to find, run and write `.xts` test suites. To install it, copy the `skills/xts` folder into `~/.claude/skills/` or `~/.agents/skills/`, or into a repository's `.agents/skills/`:

```bash
mkdir -p ~/.agents/skills
cp -r skills/xts ~/.agents/skills/
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines.

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE).

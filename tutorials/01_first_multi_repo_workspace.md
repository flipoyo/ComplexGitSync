# Tutorial 1 of 8 — Your First Multi-Repo Workspace

*Created: 2026-06-30*

## Abstract — read this first

**What this document is.** The first of eight tutorials in
[`tutorials/`](README.md): how to install a small sample project,
`CGSil1`, as a GitTree — standalone with `bootstrap`, the usual way, or
nested with `initialise` — and what the difference is.

**Why it exists.** Every other tutorial starts from a READY tree. This one
gets you there, on a project where nothing of your own is at risk.

**What you will find.** A quick start, the sample tree and its `.cgs`, the
two install modes side by side, then each install in a few commands.

**Who it is for.** Anyone new to `cgitsync`.

**What you need to do with it.** Install the tree once, standalone. Then go
on to [Tutorial 2](02_working_with_a_tree.md), which works on that tree.

```mermaid
graph LR
    IDX["tutorials/README.md<br/>index"] --> T1["01 — first workspace<br/>YOU ARE HERE"]
    T1 -->|"bootstrap (standalone)<br/>or initialise (nested)"| READY["READY tree"]
    READY --> T2["02 — working with a tree"]

    classDef here fill:#1565C0,color:#fff,stroke:#111,stroke-width:2px;
    class T1 here;
```

---

## Getting started

Five minutes, bash (on Windows, Git Bash). Install the tool once, fetch the
sample's description, and build the tree:

```bash
git clone https://github.com/flipoyo/ComplexGitSync.git "$HOME/tools/ComplexGitSync"
cd "$HOME/tools/ComplexGitSync"
pixi install
curl -L -o "$HOME/CGSil1.cgs" https://gitlab.com/CGS_test/CGSil1/-/raw/main/CGSil1.cgs
pixi run cgitsync bootstrap "$HOME/CGSil1.cgs" --force-protocol https
export CGSHOME=/home/you/.cgs/CGSil1-<timestamp>   # the line bootstrap printed
pixi run cgitsync status
```

`status` lists three repositories, `clean` and `synced`, and ends with
`errors=0`. That is a READY tree. Every command is a Pixi task, typed from
the ComplexGitSync clone: `pixi run cgitsync ...`, never a bare
`cgitsync ...`. The rest of this tutorial explains what just happened, and
shows the other way to install.

---

## 1. The sample project

`CGSil1` (<https://gitlab.com/CGS_test/CGSil1>) is a sandbox: four small
repositories, on GitLab and GitHub, nested inside each other.

```text
CGSil1        the root (GitLab)
├── CGSil2    a child (GitLab)
└── CGSih1    a child (GitHub)
    └── CGSih2    a child of CGSih1, declared in CGSih1's own .cgs
```

Its whole description, `CGSil1.cgs`, is three lines:

```toml
project = "CGSil1"

repos = [
    "gitlab:CGS_test/CGSil1",
    "gitlab:CGS_test/CGSil2",
    "github:flipoyo/CGSih1",
]
```

Everything else has a default: branch `main`, SSH access, and each
repository placed at its own name. `CGSil1` matches the project name, so it
is the root. `CGSih2` is not listed: it comes from the `.cgs` that `CGSih1`
carries itself. The user guide (`docs/MASTER.pdf`, *Local Authoring Spec*)
describes every field.

## 2. Two ways to install

ComplexGitSync manages a project from **outside** it (standalone) or from
**inside** it (nested). The choice is made once, by the command that builds
the tree. Everything after that works the same way.

```text
Standalone — bootstrap                       Nested — initialise

~/tools/ComplexGitSync/    the tool          ~/work/CGSil1/             the root = CGSHOME
                                               ├── ComplexGitSync/      the tool, inside
~/.cgs/CGSil1-<timestamp>/   CGSHOME           ├── CGSil2/
  ├── CGSil2/                                  └── CGSih1/
  └── CGSih1/                                        └── CGSih2/
        └── CGSih2/
```

| | **Standalone: `bootstrap`** | **Nested: `initialise`** |
|---|---|---|
| The tool | One clone, outside every project | A clone inside the project's root |
| The root repository | Cloned by `bootstrap`, with the rest | Cloned by you, before the tool |
| Later commands find the tree by | `export CGSHOME=...` | Where the tool sits |
| One tool for several projects | Yes | No |
| Use it for | **Any project — the usual choice** | Projects that ship the tool with their content, such as hydrological digital twins |

Each command refuses the other's job and names the right one. A `.cgs`
clones over SSH by default; these tutorials add `--force-protocol https` to
every command that clones, so they work without an SSH key (the user guide,
*SSH or HTTPS*, says how to switch later).

## 3. Standalone install with `bootstrap`

**Install the tool**, once, anywhere outside the project, as in *Getting
started*. Every `pixi run cgitsync ...` is typed from that directory.

**Get the project's `.cgs`**, and check it without cloning anything:

```bash
curl -L -o "$HOME/CGSil1.cgs" https://gitlab.com/CGS_test/CGSil1/-/raw/main/CGSil1.cgs
pixi run cgitsync validate "$HOME/CGSil1.cgs"
pixi run cgitsync view-tree "$HOME/CGSil1.cgs"
```

**Build the tree:**

```bash
pixi run cgitsync bootstrap "$HOME/CGSil1.cgs" --force-protocol https
```

`bootstrap` creates a new directory under `$HOME/.cgs/`, named after the
project the `.cgs` declares (`CGSil1`) followed by the time it was made,
clones every repository into it, and ends with:

```
READY ready=true complete=true gittree_created=true gittree_active=true root=/home/you/.cgs/CGSil1-<timestamp>

To use this workspace, run:
  export CGSHOME=/home/you/.cgs/CGSil1-<timestamp>
```

**Point the tool at it**, with the line it printed:

```bash
export CGSHOME=/home/you/.cgs/CGSil1-<timestamp>
pixi run cgitsync status
```

Every command prints the workspace it is acting on. When you start another
project in the same shell, export its `CGSHOME` too. To name a workspace
yourself, add the name after the `.cgs`: `bootstrap "$HOME/CGSil1.cgs" trial
--force-protocol https` lands on `$HOME/.cgs/trial-<timestamp>`.

## 4. Nested install with `initialise`

The same tree, built from inside. Skip this if you did section 3; it is here
so the difference is concrete.

```bash
git clone https://gitlab.com/CGS_test/CGSil1
cd CGSil1
git clone https://github.com/flipoyo/ComplexGitSync
cd ComplexGitSync
pixi install
pixi run cgitsync initialise ../CGSil1.cgs --force-protocol https
pixi run cgitsync status
```

You cloned the root yourself, and its `CGSil1.cgs` came with it.
`initialise` clones the other repositories around it. No export is needed:
the tool finds the tree from where it sits.

## 5. What you have now

A READY tree: every repository cloned, on its branch, and a first State
recorded in `$CGSHOME/.cgitsync/`. [Tutorial 2](02_working_with_a_tree.md)
works on it — changing files, committing, pushing, releasing, and going
back to an earlier State.

If cgitsync later refuses a commit because the pair gate wants an
orchestrator record, a person commits with
`pixi run cgitsync commit "<message>" --human` or `--human "<their reason>"`.
The reason goes in the run log and the ledger, never in the commit message.
An agent never types it.

| Command | What it does |
|---|---|
| `pixi run cgitsync validate <file.cgs>` | Check a description, clone nothing |
| `pixi run cgitsync view-tree <file.cgs>` | Draw the tree it describes |
| `pixi run cgitsync bootstrap <file.cgs> [name] --force-protocol https` | Standalone: clone the whole tree into a new workspace, named after the project unless you give a name |
| `pixi run cgitsync initialise <file.cgs> --force-protocol https` | Nested: clone the tree around a root you cloned |
| `--force-protocol https` | Clone over HTTPS instead of the `.cgs` default, SSH |
| `pixi run cgitsync status` | Where every repository stands |

`tests/integration/test_tuto_cgsi1.py` runs both installs against local
copies of these repositories.

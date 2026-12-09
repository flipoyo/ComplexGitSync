# Changelog

## 9.6.0 - 2026-12-09

**A change to the branch-naming rule and a stored-format change, released as a minor version by the owner (a fifth exception,
ParentScaleBranch: the 9.x series is transient).** Every `.gts` this version writes is schema `1.5`, which 9.5.1 and earlier refuse
by name ("written by a newer ComplexGitSync"). A `1.0` to `1.4` snapshot still loads unchanged, and no State hash moves.

- **A nested Parent the tree only reads is named at its own scale.** A repository that is not the root, holds a nested `.cgs` of
  another project, is private and read-only here and is pinned by no tag is a scale Parent. Its subtree is resolved as the Parent's
  own install resolves it: for `cawaqs` on `4X`, the libraries are on `cawaqs_4X`, not on the tree's `<project>_4X` and not on a
  bare `4X` they never had. A tag still wins outright, and a tree with no such Parent changes nothing.
- **Nothing in a followed subtree moves or is written.** `checkout`, `branch create`, `merge`, `push` and `commit` leave it alone.
  A plain `pull` fast-forwards it to the Parent's tip. A branch the Parent's line lacks takes the existing fallback and is reported
  with the Parent's own command, and no longer blocks `checkout`.
- **The `.gts` records it by commit** (`scale_project`, the Parent's project, on each followed entry; not hashed).
- **The install and `status` say so.** One line per Parent names what is read and not written, the fallback notice names the command
  to run in the Parent's tree, and a hint gives the `tag = "<tag>"` line to type when a tag of the Parent names the commit followed:
  that freezes the follow into a pin, checked against its release root. No command is added.
- For Python callers: `tree/parent_scale.ParentScale.of` and `resolve`, `ScaleParent`, `MountGuard.is_scale_parent`,
  `BranchSource.PARENT_SCALE`, `WorkingRepo.scale_project`, `git_tree.propagated_flags`.

## 9.5.1 - 2026-12-05

A patch: a line at the end of four commands, and text. No stored format changes: the `.gts` is still schema `1.4`, no hash moves,
and no command is added.

- **The end of `initialise`, `bootstrap`, `pull` and `release load` names an old `<project>` branch.** A shared library that
  holds a local branch named after the project (the old line of `main` before 9.0.0) with a commit its `main` lacks is named
  once per repository, with the same sentence and the same `git` command as `status`. Nothing is renamed, merged, deleted or
  pushed, and a tree with no such branch prints nothing new. The lines go to standard error, so `--json` output is unchanged.
  For Python callers the printer is `cli/old_main_notice.announce(client, command_name)`.
- **The tutorials teach 9.0.0's branch rule and show a pinned dependency.** Tutorials 3 and 5 and the getting started, CGS file
  and worked examples chapters say the root follows the project's branch and a shared library is on `<project>_<branch>`, or on
  its own `main` when the project is on `main`. Tutorial 5 shows a read-only dependency pinned by a `tag`.

## 9.5.0 - 2026-12-05

**A stored-format change, released as a minor version by the owner (MerkleRelease MR8).** Every `.gts` this version writes is
schema `1.4`, which 9.4.0 and earlier refuse by name ("written by a newer ComplexGitSync"). A `1.0` to `1.3` snapshot still loads
unchanged. The release tag, `<project>-M.m.p`, keeps its name.

- **A release is linked to its MerkleRoot.** `release freeze` writes `release_schema = 1` and `release_root = "<64 hex>"` in the
  `[cgitsync_release]` table of the root's annotated tag. The root is a Merkle root seeded by the project's name (its `os_id`)
  over the commit of every repository the release lists, each placed by its path in the tree. It is computed from the commits
  alone, so anyone recomputes it from the remotes, with no `.gts`. A nested pinned project that carries its own root counts as
  one component of the parent's. Component tags stay lightweight. No existing hash, State name or golden vector moves.
- **`release load` checks it.** Before anything moves, the commits the release lists must hash to its root; a tag edited
  afterwards is refused by name and nothing is moved. After the load, the commits now held must hash to it too, else the
  command says so and leaves the tree detached as loaded. A release made before this version has no root and loads as before.
- **`release list` shows it:** a new `ROOT` column, the first 12 hexadecimal digits, empty for an older release, and a
  `release_root` key in `--json`.
- **A pin is checked against the root its tag carries.** After a pinned project is cloned, the commits it holds must hash to the
  `release_root` of the root repository's tag, or the install is refused by name, with the repository that differs, before the
  tree is `READY`. A tag with no root, made before this version or by hand, installs with a warning that its commits are
  unverified.
- **The `.gts` records the root of a verified pin** (`pinned_root`, on the pin's root repository only, not hashed). A second
  `bootstrap` from that `.gts` checks the commits against the recorded root, not the tag, so a tag moved on its remote, even with
  its body rewritten to match, is refused.
- For Python callers: `MerkleRoot.release_root`, `component_hash`, `nested_value`, `OperatingSpace.release_root`,
  `ReleaseLink` (`tree/release_link.py`), `WorkingRepo.pinned_root`, `PinVerifier` (`orchestre/pin_verifier.py`).
- The core specification of every hash is now its own file, `MerkleCore.md` of the local specification.

## 9.4.0 - 2026-12-04

**A stored-format change, released as a minor version by the owner's third exception.** Every `.gts` this version writes is
schema `1.3`, which 9.3.0 and earlier refuse by name ("written by a newer ComplexGitSync"). A `1.0`, `1.1` or `1.2` snapshot
still loads unchanged. The rule that a snapshot an older tool refuses is a major release is set aside for this one because
HTBS needs its dependencies pinned now: the owner's third exception, for the fix of the first run of HtbsReady (a `checkout`
that failed on the CaWaQS libraries, which never had the branch the tool derived for them).

- **A `tag` on an entry pins it.** A dependency you only read is installed detached at its tag and stays there:
  `checkout`, `branch create`, `merge`, `push` and the branch-drift check leave it at its commit, and no branch is derived
  for it. `status` measures it against its tag and commit, and the pre-flight of `merge` and `push` accepts it detached, with a
  warning when it is not at its tag. `release load` moves what it can onto a release's tags and leaves a pinned entry where it is,
  with a warning. A tag typed on the **root** entry is not a pin: it installs detached as before and `branch create` then
  `checkout` start work from it.
- **A tag typed on a nested project is inherited** by every repository its own `.cgs` declares, however deep, unless one of
  them types a tag of its own; a branch typed on such a repository is ignored. A repository that does not hold the tag is
  refused by name before anything is cloned, with the repository and the tag. HTBS pins CaWaQS's libraries with
  `tag = "cawaqs-4.4.0"` on the `cawaqs` entry.
- **The refusal of 9.0.2 is lifted.** A `.cgs` that types `tag` on any entry is valid again, and so is a `.cgs` the tool writes
  from a tree whose dependency is pinned (`memory reboot` exports one).
- **The `.gts` records a pin by tag and commit, no branch.** The new optional `pinned_tag` of a `[[repo_state]]` is written only
  for a declared pin, with no `default_branch`, `fallback_branch` or `fallback_applied`. It is not hashed, so no State hash moves.
  A tagged entry of a `1.2` snapshot, or one a `release load` moved onto a tag, is not adopted as a pin.
- **A clone never deletes a commit only a local tag holds.** A commit held by a tag the remote has counts as published; a local
  tag that was never pushed does not. An entry that targets a pin is no longer cloned again on `<project>_<branch>` at install,
  and the running tool checked out on its tag is `READY`.
- For Python callers: `WorkingRepo.pinned_tag`, `git_branch.targets_tag(entry)`, `git_repo.remote_tags.RemoteTags`.

## 9.3.0 - 2026-12-04

**A refusal where there was none, released as a minor version (the owner's decision).** `add`, `commit` and
`release freeze` now refuse what they accepted: a repository nested in another that no `.gitmodules` declares. In 9.1.0
and 9.2.0 the working copies of parallel workers, left inside the tree, were committed as gitlinks to commits no remote
held.

- **No stray repository enters a commit.** `add` (without paths), `commit` (`--human` included, `--no-stage` too, which
  reads the index only) and `release freeze` refuse, before anything is staged, a gitlink that `.gitmodules` does not
  declare and, when they stage everything, an untracked repository or worktree that `git add --all` would turn into one. The
  message names the repository, the path and the command that settles it. A repository the `.cgs` declares gets no
  exception: the message names the missing `.gitignore` line. `push` does not check.
- **`status` warns.** Each such repository prints one `warning:` line; the `errors` count is unchanged.
- For Python callers: `ComplexGitSync.tree.operations.stray_repository_guard.StrayRepositoryGuard`.

## 9.2.0 - 2026-12-03

**A removed flag, released as a minor version by the owner's decision.** `commit --owner-override` (9.1.0) is gone and
`--owner-override` is refused by argparse, with no alias. The rule that a removed documented flag is a major release is set
aside for this one, because the flag had been out since 9.1.0 and only the owner was told to type it: the owner's second
exception.

- **`commit --human [REASON]`** commits past the pair gate and past nothing else. `--human` alone means
  `--human "human override of the agentic"`. The run prints `pair gate skipped by a human: <reason>`, and keeps the reason,
  typed or default alike, in the `commit_start` run-log event (key `human`) and in the ledger entry of the commit, never in
  the commit message. A blank reason is refused with `--human needs a reason or none`. The commit-message policy, the staging
  and the branch check still apply. The gate's own refusal never mentions the flag, and an agent never passes it.
- For Python callers: `commit(human=)` replaces `commit(owner_override=)`; the default reason is
  `ComplexGitSync.tree.human_override.HUMAN_REASON`.
- The tutorials 1 and 2 present the flag where a new user first meets the pair gate.

## 9.1.0 - 2026-12-03

**A stored-format change, released as a minor version by the owner's decision.** A `.gts` written by 9.1.0 is schema `1.2`.
A `1.2` snapshot that holds a drifted node (see below) cannot be read by 9.0.2, which refuses it. A `1.1` snapshot from
9.0.2 still loads here unchanged. HTBS pins `HT-BETA-v9.0.2`: do not mix the two versions on one Operating Space. The rule
that a snapshot an older tool refuses is a major release is set aside for this one, because 9.0.2 has only just started, and
that is the owner's exception.

- **`commit --owner-override "<reason>"`** commits past the pair gate and past nothing else. The run prints
  `pair gate skipped by the owner: <reason>`, and keeps the reason in the run log and in the ledger entry of the commit, never
  in the commit message. A blank reason is refused. The commit-message policy, the staging and the branch check still apply.
  The gate's own refusal never mentions the flag, and an agent never passes it.
- **A refusal that says why.** The pair gate names a record that names the ticket but fails the role test, and which test;
  `self-history add` refuses a record whose worker and orchestrator roles are the same, writing nothing.
- **`merge --strategy-option ours|theirs`**, on `merge` and `merge --into`, settles every conflicting hunk for one side
  (`git merge -X`). One value per run; the plan and the dry run state it for each repository, and a conflict it cannot settle
  still blocks the merge. It cannot be combined with `--resolve`.
- **`merge --into` names what it leaves behind.** The plain form and its dry run print one note naming the private/local
  repositories still on the source line, and the command that finishes them (`--private`, or `--all` next time). Nothing
  else about the plain form changes.
- **`push` reports what it pushed.** Every planned repository is tried and logged as a `push_repo` event with its branch,
  remote and result (`pushed`, `up-to-date`, `skipped`, `failed`). `pushed` counts only the repositories whose remote moved.
  When one was skipped or failed, the run pushes every other repository, then ends in error (exit 1), naming each one not
  pushed and why. It writes no State and no ledger entry. Before, a push of a branch the remote already held counted as pushed.
- **A tree whose branches drifted is seen, refused and taken back.** A repository checked out on another branch than its
  snapshot records, or detached, is shown by `status` as `[BRANCH-DRIFT]` and the tree is not `READY`. `commit`, `push`,
  `merge`, `merge --into`, `tag` and `release freeze` now refuse such a tree before they touch anything, naming each node;
  `add` and `status` still run. **`cgitsync branch adopt`** shows, node by node, what taking the live branches would change and
  changes nothing; **`cgitsync branch adopt --apply`** writes them into a new `.gts` and a ledger entry (`branch-adopt`, from
  the working tree). It runs no `checkout`, `merge` or `push`. A detached node, or a branch the remote lacks, is reported,
  not taken, and ends the run in error.
- **Pending self-history records are named.** When records exist only in this Operating Space and no `.self-history`
  repository is adopted, `push` and `status` print one note: how many, and `cgitsync self-history adopt`.
- For Python callers: `commit(owner_override=)`, `merge(strategy_option=)`, `merge_into(strategy_option=)`,
  `merge_plan(strategy_option=)`, `merge_into_plan(strategy_option=)`, `merge_left_behind_note()`, `branch_adopt(apply=)`,
  `pending_self_history_note()`; `push` raises `PushNotComplete` (its `outcomes`) and `last_write_outcomes` holds one
  `PushOutcome` per repository; `SyncState.BRANCH_DRIFT`; the new classes `BranchDrift`, `BranchAdopt`, `GateFinding` and
  `LeftBehind`.

## 9.0.2 - 2026-12-02

- **A `tag` on an entry of a `.cgs` is refused by name**, for every entry but the root, before anything is cloned. A tag on a
  dependency does not keep a pin: it is lost without a warning after a fetch or a `checkout`, or fails at install. The root
  keeps `tag`, and `release freeze` and `release load` are unchanged. To pin the tool to a version, type a release branch nobody
  moves as its `default_branch`, with `private = true`. See *Pinning the tool to a version* in the user guide.

## 9.0.1 - 2026-12-02

- **`merge --into` names the command that opens its target.** When the target is a project branch the root holds, locally or
  on its remote, and some repositories have not made their own branch for it, the refusal says once for the whole tree:
  `cgitsync branch create <target>`, then run the merge again. `--dry-run` prints the same note. A target the root holds
  nowhere keeps its typing-mistake wording and offers nothing. `merge --into` still creates no branch.

## 9.0.0 - 2026-12-02

**Breaking: the branch a shared repository is on changes.** `main` is shared by every project that uses a repository and is
never prefixed. Every other line is `<project>_<D>`. A library of project `cawaqs` on `cawaqs`'s `main` is now on its own
`main`, no longer on a branch named `cawaqs`, and no `cawaqs_main` exists. See *The branch-naming contract* in the user guide.

- **D** is the `default_branch` an entry types, else the D its parent passes down, else the project's branch. The repository
  is on `main` when D is `main`, and on `<project>_D` otherwise. Only a name passes down, so the project's name is applied
  once. Private repositories, the memory and tags are unchanged.
- **`branch` is gone from the entries of a `.cgs`.** `default_branch` is the one key. A `.cgs` that writes `branch` is refused
  by name (*uses the removed key 'branch'; use 'default_branch'*), and `cgitsync` no longer writes it. The `.gts` is unchanged.
  A `default_branch` typed on an entry now gives `main`, or `<project>_<it>`, on every project branch; before, it was used as
  written.
- **Two `.cgs` that type different `default_branch` values for one repository are refused by name**, naming both files,
  before anything is cloned.
- **A branch named after the project** (the old line of `main`) that holds commits the repository's `main` lacks is named by
  `status`, with the `git` command that merges it. Nothing is renamed, merged, deleted or pushed.
- For Python callers: `BranchResolution` gains `declared`; the new classes `OldMainLine` and `BranchClash`.

## 8.18.1 - 2026-12-01

8.18.0 was never released; its work is this entry.

- **`push`, `pull`, `status`, `add`, the installs and the releases now run DVC** for every repository that declares
  `data`, in the `dvc` Pixi environment. A Git-only tree is unchanged. Only the first `dvc add` of a new output is
  typed by hand. See *A tree with DVC data* in the user guide.
- `push` publishes each output's data, and checks the remote holds it, before its Git refs; it never publishes an
  input (private and not writable). Only the data of the checked-out commit is published; `tag` runs no data step.
  It refuses, before any repository moves, a pointer naming data that neither the clone nor the remote holds.
- **Changed data is never missed.** Before `push` or `release freeze` writes anything, every data repository is
  asked what differs from its pointers, a fetched file deleted by hand included. `push` warns for an output and refuses for an input; a freeze refuses both.
  A check that cannot run is never counted as clean.
- `release freeze` checks the data and its remotes first, never records data itself, and publishes and verifies the
  data of its final commits before any Git push or tag. A failure there keeps the local commits and releases nothing.
- `add` updates the tracked outputs that changed (`dvc add`) and stages their pointers. It never tracks a new file,
  never touches an input, and refuses a pipeline output.
- `bootstrap` and `initialise` fetch the data after Git, and their `data:` line says whether it is present. An
  install from a `.cgs` still finishes whatever the data says.
- **New failure.** `pull`, `release load` and `bootstrap` from a `.gts` exit `1` with `NOT_READY` when some data
  cannot be fetched, naming the command to run next; Git is not rolled back. This includes running them without DVC
  on a tree that declares data.
- `status` has a `DATA` column, and `--json` a `data` field, in a tree holding data. `view-tree` marks `[DVC]`.
- Data changes are read from `dvc data status`: `dvc status` reports a changed file whose old cached copy is gone
  only as "not in cache". Data never fetched is now `NOT_MATERIALIZED`, and a pipeline whose code changed with its
  outputs untouched is `READY`.
- `release load` fetches the data the restored State declares, whatever the loaded tree declared.
- Asking a data remote what it lacks now has the time limit of a transfer, six hours, not 120 seconds.
- For Python callers: `DataNotReadyError` (a `GitSyncError`); `DataManager.plan()`; `DataPlan` gains `owned`,
  `metadata` and `refused`. `push` and `release freeze` run the `inspect` phase, and a freeze runs no
  `pre_git_commit`.
- The end-to-end DVC scenario is marked `roundtrip` and is run on demand, not in CI:
  `pixi run -e dvc python -m pytest -m roundtrip`.

## 8.17.1 - 2026-12-01

8.17.0 was never released; its work is this entry.

- **DVC is now a data backend.** It is an optional Pixi environment, `dvc` (DVC with SSH support, pinned in
  `pixi.lock`); the default environment installs no DVC, and a Git-only project is unchanged. Without it, a data
  repository is reported `UNSUPPORTED`. `push`, `pull`, `status` and `release freeze` do not run DVC yet.
- A data repository can name its server: `data = { backend = "dvc", service = { alias = "store-1", path =
  "/srv/dvc/forcing" } }`. SSH resolves the alias from your own configuration. At the end of `bootstrap` and
  `initialise`, cgitsync writes the remote into `.dvc/config.local` when DVC has none (it never changes one), and
  prints one line per data repository saying whether its remote answers. No answer stops an install. The State records
  the alias and the path, and its name attests both; a State with `{ backend }` alone keeps its name.
- A data remote is checked file by file as well as with `dvc status -c`, which alone calls a remote complete when one
  file of a tracked directory is gone from it. DVC's own messages are never repeated, because they can name a server.
- **New refusals, with no override.** `commit`, `push`, `tag` and `release freeze` refuse a change that adds a server
  address (IPv4, IPv6 or a provider reverse DNS name, loopback included; the documentation ranges are allowed) to a
  `.cgs`, `.gts`, `pixi.toml` or `.dvc/config`, and an `ssh://` remote in `.dvc/config` whose host is not a bare
  alias. Anything shaped like an address counts, so a four-part version number, a netmask or `0.0.0.0` on an added
  line is refused too. `push` judges the branch it is about to send, even when another one is checked out. An address
  already on the remote you push to blocks nothing; one that only another remote holds is still new. When Git cannot
  list the changes, the command is refused. A file under a git-crypt path is not read by this check.
- The memory refuses or masks addresses: a State or self-history record that would hold one is refused (so a
  `gitprovider_url` written as an IP address must become a host name), and in the recorded command line and commit
  messages it is replaced by `***`. A State is written after Git has acted, so when one is refused the Git change is
  already made.
- **Not checked for addresses:** a release tag's message, which carries the commit message and the project's State;
  the other commands that push (the `branch` commands, `anonymise`, the memory commands, `omniscience register` and
  `observe`, and `--commit-gitignore`), some of which can carry commits made outside cgitsync; the run logs, which
  stay on your machine; and environment records.
- For Python callers: `DataManager.dispatch` and `dispatch_all` now require `phase=`; `DataBackend` gains
  `configure()` and `inspect(..., read_only=)`; `client.data_reports` holds the install's verdicts.

## 8.16.3 - 2026-11-30

- The root repository keeps the `data = { backend = "dvc" }` it declares. It was accepted, then dropped without an
  error, so a State of a project whose only data was in its root declared `integrity_schema = 1` and did not record it.
  A State built from the `.cgs` now records it and declares schema 2. **In an existing workspace, run
  `cgitsync pull <spec>.cgs` once.** Commands that load the latest `.gts` follow it, so until then new States still
  lack the root's `data`. States already written stay valid and keep their names.
- A nested `.cgs` that describes its own repository (`relative_path = "."`) can declare its `data`, and no longer loses
  it. One that declares none keeps what the parent `.cgs` declares. Two declarations that differ are refused, naming
  the repository and both files. Nothing changes for a project without data.

## 8.16.2 - 2026-11-27

- A nested `.cgs` can declare the ComplexGitSync that runs `initialise`. A declared entry that holds the running tool is
  adopted where it is: its `origin` is checked against the declared repository (a clone of another repository is refused by
  name before anything is deleted), its branch and commit are recorded in the State, and it is never deleted, re-cloned or
  moved. A branch other than the one the tree derives is reported with the `git checkout` line to run afterwards.
- `nested_config = "auto"` still reads only a `*.cgs` at the root of a repository, but it no longer fails silently on one
  that keeps its specs in `.config/`: the install and `status` warn, naming the files and the `nested_config =
  ".config/<file>.cgs"` spelling. When `auto` does graft a root `.cgs`, the install names the file and the number of
  repositories it brought. No tree changes, and no State changes.
- Documented: the three environment keys of a `.cgs` (`environment.tools`, `environment.manifests`, `environment_root`),
  with tutorial 3 and the user guide. `environment_root` is a label. The example specs no longer repeat the built-in
  manifest patterns, which changes nothing that is read.
- The developer specs `cgitsync-alpha.cgs` and `cgitsync-ht-beta.cgs` moved from `examples/` to `.config/` at the root,
  where the projects that conform to the agentic layout keep theirs.

## 8.16.0 - 2026-11-27

- The work of the `data-encrypt` line is merged into `HT-BETA`; its three entries (8.10.0, 8.10.1 and 8.11.0 there,
  never released under those numbers here) are this one.
- Repositories encrypted with `git-crypt` are now guarded. In a clone that was never unlocked, `commit` and
  `release freeze` refuse a new file under an encrypted path, and `push` refuses commits that hold one in clear, each
  naming the repository and the file; there is no override. `status` gains a `CRYPT` column (`locked`, `unlocked`)
  when a repository of the tree is encrypted, and `status --json` a `crypt` field on every repository. A repository
  with no attributes at all is answered `-` at once, so a large one costs nothing more. `bootstrap` and `initialise`
  end with one line naming the repositories that are encrypted and locked. `cgitsync` still never unlocks a
  repository and never handles a key.
- A project can keep its name out of the repositories it shares: `anonymous = "sequence"` or `"hash"` in the `project`
  table of its `.cgs` files it under an alias in every shared repository (branches, the States in the memory, the
  memory's commit messages, the omniscience record). The alias is chosen at `bootstrap` and `initialise` against the
  claim file each alias branch carries, and recorded in the State; a State of an anonymous project records no machine
  path. New command `cgitsync anonymise [--dry-run] [--delete-old]` moves a tree that already shares its name onto its
  alias without rewriting history. An anonymous project whose name is shaped like an alias, and any unknown key in the
  `project` table, are now refused by `validate`. Nothing changes for a project without the option.
- A branch made fresh in a shared repository of an anonymous tree carries the claim whether it begins at the bare
  branch's tip (8.15.1) or at the commit the repository is on.
- The unsafe git-crypt keys and the encrypted test tree of the prototype moved from the root of the repository to
  `tests/fixtures/git-crypt/`, so a branch users install holds no key file, even a test one.

## 8.15.1 - 2026-11-27

- A derived branch begins where the bare branch is. `checkout` and `branch create` used to start a missing
  `<project>_<branch>` at the commit a repository was on, even when it already held the bare `<branch>`, so a
  shared repository such as the docs landed on another branch's content. It now begins at the tip of the bare
  branch (local, or its remote's), with no upstream so that a push creates the derived name and never writes to
  the bare one, and says so with one line per repository.
- A branch the tree merely landed on is no longer taken for one the `.cgs` typed. A shared repository whose
  recorded `default_branch` is a derived name is the tool's own, so the ref beside it, written by an older tool or
  a typo, no longer pins it and every later `checkout` follows the tree. A branch typed on an entry still wins.
- `checkout` of a name no repository holds, when it is close to one the tree has (`data-encryupt` for
  `data-encrypt`), is refused before anything moves, naming the branch it may mean and the `branch create` line
  that makes the new name on purpose. `checkout` still creates any other new name.
- The warning that a `checkout` replaces the running ComplexGitSync is now given when the root holds the branch only
  from its remote, which is the case when the branch has never been checked out here.

## 8.13.1 - 2026-11-25

- `cgitsync version diagnose` and `version bump` now find a `bump-version` or
  `bump-build` task declared in a Pixi feature (`[feature.<name>.tasks]`), as
  well as in `[tasks]`. A task the default environment does not have is run
  with `pixi run -e <environment>`, the first environment of `[environments]`
  that has it, and the `BUMP` and `BUILD` columns and the bump report say
  `task (<environment>)`. `--json` rows carry a new `environment` key. A task
  whose script is in a repository the tree declares but has not checked out,
  such as a private mount, is the new verdict `not mounted` (it refuses a bump
  like `task needed`) instead of `task needed`.
- The rule that names every repository's branch is now a documented contract:
  the user guide has one section, "The branch-naming contract". The rule itself
  is unchanged. From now on a change to it is a breaking change, released as a
  major version.

## 8.12.0 - 2026-11-24

- The run log's `private_branch_missing` event is renamed `branch_missing`. It
  was also written for libraries and other repositories that are not private,
  which made a normal first install look like a fault. Each event now carries
  `scope` (`project` or `private/local`, as `status` shows it), `root` (the
  root waiting on its level) and `tree_branch`. The Python attribute
  `ComplexGitSyncClient.missing_private_branches` is renamed
  `missing_branches`, with the same new fields, and no alias is kept.
- The install no longer prints one warning per repository left on its
  fallback branch. It ends with one block: the repositories still waiting,
  grouped by scope, that this is expected on the first install of a branch,
  and one line to run, `cgitsync branch create <branch> && cgitsync checkout
  <branch> && cgitsync push` (without `push` in a tree that holds no private
  repository). A private, writable repository now gets that same line instead
  of being asked to create its branch by hand. `status` prints the command
  once, after the list of repositories off their branch.

## 4.4.3 - 2026-10-08

- No change to the tool's behaviour. `pixi run check-ceilings` now also finds a
  dead `.agent/` path when the path is wrapped over two lines in a comment or
  docstring, and the few it found are fixed. Wording and section citations
  that still named the old locations of the planning tickets and the
  versioning rule are corrected.

## 4.4.2 - 2026-10-08

- No change to the tool's behaviour. The developer install
  (`examples/complexgitsync4dev.cgs`) now mounts six agentic repositories
  instead of eight: `.versioning` is folded into `.dev` (which also receives
  the planning tickets from `.localSpec`) and `.auto` is dropped. A checkout
  bootstrapped from the earlier file keeps working, and its two old
  directories can be deleted. `pixi run bump-version` now runs the script from
  `.agent/.local/.dev/scripts/`, and `pixi run check-ceilings` also fails on a
  dead `.agent/` path cited in the code.

## 4.4.1 - 2026-10-07

- The developer documentation and the code's own description of the branch
  rule now state the 4.4.0 fallback default exactly: the target chain and the
  fallback chain are drawn separately.

## 4.4.0 - 2026-10-07

- A repository that declares no `fallback_branch` now falls back to `main`
  instead of to its own `default_branch`, so a missing branch lands on `main`
  rather than failing with `expected one of ['x', 'x']`. A private, writable
  repository still falls back to its own `default_branch`. A `.cgs` that
  relied on falling back to its `default_branch` should now name it in
  `fallback_branch`. A tree whose entries relied on that old default records
  its next State under a new name once, because the fallback is part of what
  a State records; States already written are unchanged.

## 4.3.4 - 2026-10-07

- The documentation's `discover --write` examples now validate the draft
  where 4.3.3 writes it, inside the scanned directory, and the Python API
  guide names `DiscoverReport.written_to`. The run log records the path
  actually written.

## 4.3.3 - 2026-10-07

- Fixed: `discover ROOT --write FILE` with a relative `FILE` wrote it in the
  current directory. It now writes it inside `ROOT`, the tree the draft
  describes, and prints that path. An absolute `FILE` is unchanged.

## 4.3.2 - 2026-10-07

- A bootstrapped workspace's name now has a dash between the project name and
  the time it was made, `$HOME/.cgs/<project name>-<timestamp>`, so a name
  ending in a digit stays readable (`CGSil1-20261007104123`).

## 4.3.1 - 2026-10-07

- Fixed: `bootstrap` given a name that is not a single directory name (such
  as `../x`, or a `.cgs` whose project name contains a `/`) now refuses in one
  line and exits 2, instead of printing a traceback.

## 4.3.0 - 2026-10-07

A bootstrapped workspace is now named after its project.

- `bootstrap` now names the workspace after the project: `cgitsync bootstrap
  x.cgs` lands on `$HOME/.cgs/<project name><timestamp>`, where the project
  name is the one the `.cgs` or `.gts` declares, instead of
  `$HOME/.cgs/CGS<timestamp>/<name>`. The name argument is now optional; give
  it to use a name of your own (`$HOME/.cgs/<name><timestamp>`).
  `--cgs-path DIR` is unchanged and still gives `DIR/<name>`. Workspaces
  made before keep working where they are.

## 4.2.4 - 2026-10-06

Working on after a release now works.

- Fixed: after `freeze-release`, the next `push` pushed the release tag again
  instead of the branch, so new commits never reached the remote, while it
  reported `origin/<release> (+N)`. **If you pushed after a release, run
  `cgitsync status`: a repository shown `ahead` still holds commits only on
  your disk, and `cgitsync push` now sends them.** A workspace in this state
  is put right on its next command, with a warning; nothing to do by hand.
- Fixed: `tag` and `freeze-release` no longer record the tag as the branch
  every repository is on. The tree stays on its branch; the State a release
  records names that branch and the exact commit of every repository.
- Fixed: `checkout <tag> --ref-kind tag` created a local branch named after
  the tag and checked that out, so the release was not restored. It now
  checks out the tag itself, detached, creates no branch, refuses before
  changing anything when a writable repository lacks the tag, and leaves a
  read-only repository, and the memory, where they are, with a warning.
- Fixed: when `freeze-release`'s own last step makes a commit, it now pushes
  the branch as well as the tag, so the remote branch is never behind its
  release.
- `push` never pushes a tag as if it were a branch.

## 4.2.1 - 2026-10-02

- `branch delete` now refuses, with nothing deleted, when origin has moved a
  branch since the check, so a commit pushed in between is never lost.
- `memory as-of`, `list`, `explore` and `show` now find a deleted chapter by
  the address the ledger recorded for it.
- `branch check` on a branch no repository has now says so, and exits
  non-zero.

## 4.2.0 - 2026-10-02

A closed branch can now be deleted by any tool, even plain Git, without
losing a commit.

- `branch close` first keeps every commit the branch alone holds on the
  project's permanent `ancestors` branch (`<project>_ancestors` in a
  private/local repository), records each move in the ledger, and checks the
  ledger still verifies. Only then does it rename. `ancestors` only ever gains
  a commit, and is never closed, deleted or forced.
- `branch close` on a branch that is already closed keeps and records what it
  alone holds, and renames nothing.
- New `branch check <branch>` says, per repository, what deleting a branch
  would lose, and whether `ancestors` already keeps it: `safe`, `recorded` or
  `needs ancestor`. It changes nothing but remote-tracking refs.
- New `branch delete <branch>` deletes a closed branch on origin and locally.
  It first keeps and records anything not yet kept, reusing what the close
  recorded, and refuses with nothing deleted if any step fails.
- `branch list` marks the closed branches `ancestors` keeps, and names deleted
  branches whose history it still holds.
- `memory as-of`, `memory list` and `memory explore` take `--branch` to read
  another chapter of the memory, even one whose branch was deleted, and say
  where they read it. `memory show` finds such a State too.
- `verify` checks every recorded move and reports one that does not resolve
  as `UNRESOLVED_RELOCATION`.
- Fixed: `verify` could never verify the ledger entry written by a release.

## 4.1.0 - 2026-10-02

Every command now follows one grammar. Several commands are spelled
differently; what each one does, and every option it takes, is unchanged.
Typing an old spelling runs nothing and prints the new one, for example
`'close-branch' is now 'branch close'.`

- The rule: a subcommand is a plain word (`branch close`, `verify repair`).
  Anything that starts with `--` is only ever an option, never a command of
  its own. A single-dash `-x` is only ever the short form of a `--option`.
- `branch <name>` is now `branch create <name>`.
- `branch --list [--per-repo]` is now `branch list [--per-repo]`.
- `close-branch <branch>` is now `branch close <branch>`.
- `pull-force` is now `pull --force`, with the same options. With `--force`,
  `pull` does not take `--commit-gitignore`, `--git-user-name` or
  `--git-user-email`, as `pull-force` did not.
- `verify` is now `verify check`, and `verify --json` is `verify check --json`.
- `verify --repair` is now `verify repair`.
- `import-submodules <root> [--recursive]`, which only reported, is now
  `submodules report <root> [--recursive]`.
- `import-submodules <root> --apply [--recursive]` is now
  `submodules import <root> [--recursive]`.
- `init-from-submodules <root>` is now `submodules init <root>`, with the same
  options (`--cgs`, `--max-depth`, `--dry-run`, `--force`, `--force-protocol`).
- `env` is now `env show`. `env check` is unchanged.
- `memory self-history` is now `self-history list`.
- `--private` is accepted by ten commands: `pull` (with or without `--force`),
  `fetch`, `checkout`, `branch` (on `create`, `list` and `close`), `add`, `rm`,
  `commit`, `merge`, `push` and `tag`.

## 4.0.0 - 2026-10-02

Major release. ComplexGitSync now keeps the commands that read like Git, plus
the tools for installing, releasing, viewing and converting a tree. Ten old
commands and flags are removed. Three of them could delete commits that exist
nowhere else; the others were older routes that newer commands replaced. No
command or flag that remains was changed, and nothing now deletes work that no
remote holds.

Removed, and what to run instead:

- `initialise --force-reclone`: it deleted a dependency's directory and cloned it
  again even when that directory held work that exists nowhere else. There is no
  replacement flag. Commit and push the work, or move the directory aside
  yourself, then run `initialise` again.
- `clean-init`: it cleared the generated clone state and then re-cloned. Commit
  and push (or move aside) whatever you want to keep, then run `initialise`.
- `purge`: it deleted every child clone. Remove directories yourself, after
  pushing what they hold.
- `freeze`: run `freeze-release <name> <message>`, which adds, commits, pulls,
  pushes and freezes in one step.
- `freeze-release-force`: run `pull-force`, then `freeze-release`.
- `launch-release`: run `checkout <tag> --ref-kind tag`.
- `clone`: run `bootstrap` to clone a new project tree into a workspace of its
  own, or `initialise` when the project root is already checked out.
- `configure` and `create-cgs`: run `discover --write` to draft a `.cgs` from
  what is checked out, or `initialise --project <name> --repo <provider:owner/repo>`
  to install without a `.cgs`. The Python method `ComplexGitSyncClient.configure`
  is unchanged.
- `--force-gitignore-sync` (on `initialise` and `pull`): run `pull-force` yourself
  when a pull cannot sync.

Unchanged and still available: `discover` with all its options,
`init-from-submodules`, `import-submodules`, `view-tree`, `freeze-release`,
`bootstrap`, `initialise`, `pull`, `pull-force`, `close-branch` and every other
Git-like command.

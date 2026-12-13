# An institution's deployment repository (template)

The template every school's deployment repository is made from: what the school runs, pinned, in one private
repository of its own. A release of a component changes nothing here by itself; Renovate proposes it, the check tests
the proposal, and Renovate merges it once the check is green. What reaches a school is decided by its rollout stage: the
first stage gets every release, a later one only what the first stage approved (below).

```text
hosts/<host>.yaml         an adapter host: the sos-adapter CLI and the adapters it runs, each a release pin
                          (repository, version, sha256 of the package); schema: sos-adapter's deployment-v1
trust/<owner>__<repo>.allowed_signers
                          the release keys the check verifies with: a copy of each pinned repository's allowed_signers,
                          the same files the hosts have in /etc/sos-adapter/trust
school-os/layer.json      the School OS layer: the modules the school adds to the core, each by its exact version
school-os/layer.lock      their pins (version and commit), made by School OS' deploy/native/layer.php lock, never by hand
bin/check-hosts           the hosts' check (below)
renovate.json             the update proposals (below)
rollout.json              the first rollout stage's approvals (below)
.github/workflows/check.yml     the check on every pull request
.github/workflows/renovate.yml  this repository's Renovate run, every morning
```

## A new school

1. Make a private repository in the organisation from this directory (its root is the repository's root).
2. `hosts/`: one file per adapter host, named as its `host:` (sos-adapter's README, "Deployment manifest"). A host's
   `/etc/sos-adapter/sos-adapter.conf` names its file in the host's clone of this repository.
3. `trust/`: each pinned repository's `allowed_signers`, from the repository itself (never from a release), with the
   fingerprint compared as in sos-adapter's README, "Bootstrap". A new key comes as a pull request here, before the
   hosts get it.
4. `school-os/`: the modules of the school's School OS (none: remove the directory). After a change of `layer.json`:
   `php <School OS checkout>/deploy/native/layer.php lock --layer school-os`.
5. Settings (Settings → Secrets and variables → Actions, repository level: a private repository on the Free plan does
   not get the organisation's): `RENOVATE_APP_ID` and `RENOVATE_APP_PRIVATE_KEY` (the organisation's Renovate app,
   installed on this repository), `SOS_READ_APP_ID` and `SOS_READ_APP_PRIVATE_KEY` (the read-only app, for School OS).
   The Renovate app needs, besides Contents, Pull requests, Workflows, Issues and Commit statuses (read and write),
   **Checks: read** (a permission of the app itself, set once by its owner in the app's settings and accepted on the
   organisation's installation, not a repository setting): Renovate merges a pull request only once it sees the check
   green, and without that permission it sees no check at all, so nothing merges and no layer pull request opens
   (Renovate itself reports no error; the run warns). The repository's "Allow auto-merge" and required
   checks are not used (a private repository on the Free plan has no required checks): Renovate itself merges, with the
   app's token.
6. The topic `renovate-own-run` (the repository's About → Topics, or `gh repo edit OWNER/REPOSITORY --add-topic
   renovate-own-run`), always: it leaves this repository out of the organisation-wide Renovate run, so this
   repository's only run is its own (`renovate.yml`). That run leaves out,
   by name, every repository with this topic and every repository with `school-os/layer.json` on its default branch;
   the topic is a repository setting, which this directory cannot carry, and a school without a layer (step 4) has no
   `layer.json`. Without either, the organisation's run would update this repository too, next to its own run and by
   its own rules: a host's pins grouped into one pull request (`renovate/<host>-dev-deps`), not one per package. It
   has no School OS checkout either, so a layer's pull request from it would come without its lock: that is why a
   repository with a layer is left out even without the topic (that run reads the default branch only).
7. The rollout stage (below): the first stage keeps `rollout.json` and its approvals; a later stage removes its own
   and extends the first stage's (`"local>OWNER/FIRST-STAGE-REPOSITORY:rollout"`).

## The check

`check.yml` runs on every pull request, on `main` and on every push to a School OS layer branch
(`renovate/school-os-*`, below), each job only when its own files change (both on a manual run and when `check.yml`
changes): a change of the documents alone runs neither. A job that cannot run (a missing variable or token) is red,
never green. It checks only what this repository holds, the pins and the layer; the core's and the components' own
tests are their repositories' matter.

- **hosts** (`hosts/`, `trust/`, `bin/check-hosts`): every host file is taken as its host will: the file's pinned
  sos-adapter release is downloaded and verified (the signature of `SHA256SUMS` against `trust/`, the pinned digest),
  and that CLI's own read-only commands run on a scratch root: `manifest validate`, `self update plan` and
  `<instance> update plan` for every instance (the release, its signature and digest, `adapter.yaml`, the CLI range
  the adapter accepts, the binding, the units, the package's self-check). A digest that does not belong to its
  version, a version that was never released, a key the release is not signed with, an adapter the pinned CLI does not
  accept, a manifest key the pinned CLI does not read: red on the pull request, not a failed run on the host. What only
  the host knows (its Python and commands, the instance's settings, its state) the host checks itself before it
  switches.
- **layer** (`school-os/`): School OS' own `deploy/native/layer.php` on School OS `main` (the commit the server
  deploys next): `check` (the declaration, the ownership rule, Composer's check of the composed lock: a stale lock, a
  key that is not the layer's, a module whose requirement the core no longer meets) and `fetch
  --without-installation` (every package from its source, then the preflight: the target's module frame, so a module's
  extraction merged in the wrong order is red too). The server's deploy runs the same `fetch` with its installation
  before it changes anything.

Locally, in the repository's root: `bin/check-hosts` (a private release: `GH_TOKEN=<read token>`), and for the
layer `php <School OS checkout>/deploy/native/layer.php check --layer school-os`.

A private repository on the Free plan has no required checks: the check is Renovate's signal to merge (below), and a
person's own merge is not held back by it; the hosts' own checks and the deploy's `fetch` remain the last gates.

## Updates

In short: every morning's Renovate run (or one started by hand) proposes the new releases, a proposal starts only the
check jobs its files need, and a Renovate run that finds them green merges it, without a person. That holds for the
hosts' pins, the layer's modules and the actions' non-major updates. A person is needed for a red check or a failed
lock, a major action update, the approval in `rollout.json` and every pull request Renovate did not open. The details:

`renovate.yml` runs Renovate on this repository every morning (`renovate.json`). Every own package's pull request
merges itself once its check is green: Renovate's own merge, on one of its runs (no person, no GitHub auto-merge). A red
check, or no finished check, keeps it open; Renovate's own statuses never count as the check.

- a host's pin: one pull request per host and released package, version and digest together; a changed digest under
  the same version is never proposed (tampering). It opens in the morning's run, its check runs on the pull request,
  and the first run that sees it green merges it: the same morning's second pass if the check is done by then,
  otherwise the next morning;
- a layer module: one pull request per released module version (branch `renovate/school-os-<module>-<version>`), its
  exact version in `layer.json` and its pin in `layer.lock` made again by School OS' `layer.php lock --update
  <module>:<version>`, so no other module moves (School OS' `deploy/native/renovate.json`). The branch is checked on
  its push (`check.yml`); the pull request opens only once that lock passed (the branch's status `renovate/artifacts`
  green) and that check is green, and merges in the same run: in the morning's second pass if the check is done by
  then, otherwise the next morning. Renovate's runs never leave a layer pull request with an old lock (a person's use
  of its rebase box could, until the next morning's run closes it, below).
  - A release the core does not fit fails its lock, or the check (the core refuses the layer at `check` or `fetch`):
    no pull request, a warning in the run (`<branch>: the School OS layer's lock failed`, `<branch>: its check
    failed or was cancelled`); the branch is made again and tried every morning, and the pull request opens on the morning both pass.
    In the release's first two hours Renovate stops this repository's run instead (the hosts' pins wait for the next
    one).
  - Another layer pull request merged first: the next morning's run closes the other open layer pull requests
    (`… - outdated`) and proposes them again, each with a lock made on the layer as it is now (or, if that lock
    fails, as above). Do not use a layer pull request's rebase box: the morning's run does that.
  - A newer release gets a branch of its own, and Renovate closes the earlier version's pull request ("autoclosed"),
    even when the newer one's lock fails.
- the workflows' actions: the non-major updates in one pull request, merged the same way once the check passes; a major
  one waits for a person, and the runner image is raised by hand.

A pull request is rebased only when it conflicts: a merge on another host does not change a host's check, and a layer
branch made on an older layer is made again by the morning's run (above). Two pins of the same host (the CLI and an
adapter) are each checked with the other one's old pin: their combination is checked by `main`'s run after the second
merge and by the host itself before it switches. A Renovate run stops at its second merge
(it starts again once after the first), so the morning's two passes merge up to four pull requests; the rest merge
the next morning.

The own packages (`digiszter/*`, `school-os/*`: sos-adapter, the adapters, the modules) are proposed without a wait:
in the first stage as soon as they are released, in a later stage as soon as the first stage approved them (below);
third-party ones wait 14 days. A merge deploys nothing by itself: a host with `updates: mode: automatic` applies a
merged pin in its window, a manual one when its operator runs `sos-adapter … update apply`; the layer moves with the
server's next deploy.

## Rollout stages

With several schools a release reaches one designated school first, the others only once it is right there: a later
stage gets nothing of the own packages that the first stage has not approved.

- **The first stage** is the one school whose `renovate.json` does not extend another school's `rollout.json` (the
  template as it is): it gets every own release as soon as it is released, merged once its check is green. Its
  `rollout.json` holds its approvals, one rule per own package: the highest version that is right here
  (`"allowedVersions": "<=1.0.3"`), after a rule that turns every own package off. A package it does not list is not
  approved.
- **A later stage** extends the first stage's approvals: `extends` in its `renovate.json` gets
  `"local>OWNER/FIRST-STAGE-REPOSITORY:rollout"` (the Renovate app reads it), and its own `rollout.json` is removed.
  Renovate proposes to it an own package's release only up to the first stage's approval, and nothing of a package the
  first stage has not approved; a raised approval is proposed on Renovate's next run and merges itself once its check
  is green, as in the first stage.
- **Right** in the first stage means: the release's pull request merged and the check green; on its adapter hosts the
  update applied (`sudo sos-adapter auto status`: the last run ok; `sos-adapter list`: installed equals pinned, no
  rollback) and running as long as the school agreed (a day of use, a school week); for a layer module the server's
  deploy through (`layer.php fetch` with its preflight, then `apply`) and the installation's own checks green.
- **The signal** is the approval: the first stage's operator raises the package's `allowedVersions` in `rollout.json`
  to the version that is right (a new package gets its rule after the catch-all), as a pull request, and merges it.
  The pull request says what was checked; the merge is the first stage's statement that the release is right there.
- **Not right**: no approval. The later stages keep the approved version; the fix comes as the next release, and the
  first stage approves that one. The first stage itself rolls back by reverting its pin (sos-adapter's automatic
  rollback already covers a failed switch on the host).

The hosts do not report to GitHub (they pull), so the approval is a person's merge, not a machine's: the first stage's
operator reads the signal on the hosts and the server and records it here. It is the one person's step of a release:
the pins and modules merge themselves in every stage, and what a later stage may get is held by this approval alone.

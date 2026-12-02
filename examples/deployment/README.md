# An institution's deployment repository (template)

The template every school's deployment repository is made from: what the school runs, pinned, in one private
repository of its own. A release of a component changes nothing here by itself; Renovate proposes it, the check tests
the proposal, and the merge is the school's approval. The school decides alone which versions it runs.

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
rollout.json              the holds of the first rollout stage (below)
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
   The organisation-wide Renovate run excludes this repository (its own run is `renovate.yml`).
6. The rollout stage (below): the first stage adds its own holds to `extends`
   (`"local>OWNER/THIS-REPOSITORY:rollout"`); a later stage sets its wait and extends the first stage's holds.

## The check

`check.yml` runs on every pull request and on `main`, each job only when its files change; a job that cannot run (a
missing variable or token) is red, never green.

- **hosts** (`hosts/`, `trust/`): `bin/check-hosts` takes every host file as its host will: the file's pinned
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

A private repository on the Free plan has no required checks: the check is the reviewer's signal; the hosts' own checks
and the deploy's `fetch` remain the gates.

## Updates

`renovate.yml` runs Renovate on this repository every morning (`renovate.json`):

- a host's pin: one pull request per host and released package, version and digest together; a changed digest under
  the same version is never proposed (tampering);
- a layer module: one pull request per released module, its exact version in `layer.json` and its pin in `layer.lock`
  made again by School OS' `layer.php lock --update <module>:<version>`, so no other module moves (School OS'
  `deploy/native/renovate.json`); a release the core does not fit fails its lock there, and the check is red;
- the workflows' actions: non-major updates merge themselves once the check passes; the runner image is raised by hand.

The own packages (`digiszter/*`, `school-os/*`: sos-adapter, the adapters, the modules) are proposed as soon as they
are released (`minimumReleaseAge` 0 days in the first stage); third-party ones wait 14 days. No pin or module merges by
itself: the merge is the approval. A host with `updates: mode: automatic` applies a merged pin in its window, a manual
one when its operator runs `sos-adapter … update apply`; the layer moves with the server's next deploy.

## Rollout stages

With several schools a release reaches one designated school first, the others only once it is right there.

- **The first stage** is the school whose `renovate.json` keeps the own packages' `minimumReleaseAge` at `"0 days"`
  (the template as it is), and whose `extends` gets its own holds, `"local>OWNER/THIS-REPOSITORY:rollout"`, so that a
  release it held is not proposed to it again. There is one first stage.
- **A later stage** waits and follows the first stage's holds: in its `renovate.json` the own packages' rule says
  `"minimumReleaseAge": "7 days"` (the agreed wait), and `extends` gets `"local>OWNER/FIRST-STAGE-REPOSITORY:rollout"`
  (the first stage's `rollout.json`; the Renovate app reads it).
- **Right** in the first stage means, within the wait: the pull request merged and the check green; on its adapter
  hosts the update applied (`sudo sos-adapter auto status`: the last run ok; `sos-adapter list`: installed equals
  pinned, no rollback); for a layer module the server's deploy through (`layer.php fetch` with its preflight, then
  `apply`) and the installation's own checks green.
- **Not right**: the first stage's operator adds a hold to its `rollout.json`, one rule per release, e.g.
  `{"matchPackageNames": ["digiszter/adapter-predor"], "allowedVersions": "!/^1\\.0\\.3$/"}`, and merges it. The
  later stages never get that release (an open proposal of it is closed by Renovate's next run); the fix comes as the
  next release. The first stage itself rolls back by reverting its pin (sos-adapter's automatic rollback already covers
  a failed switch on the host).

The wait is the time the first stage has to find a problem: a later stage gets a release the first stage has not
held after the wait, even if the first stage has not merged it yet. Its merge stays a person's approval, so the
proposal says nothing more than "released, waited, not held".

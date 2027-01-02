# Security

remotebackups holds an SSH private key and starts rsync with it. Its web UI keeps no accounts
of its own: it is open, or locked with one shared token (`WEB_TOKEN`), with a sign-in at your
own OpenID Connect provider, or both. With `WEB_EDIT_CONFIG=true` a person behind such a
lock can also change what is copied and the options rsync gets, which makes that login
worth as much as a shell in the container; `WEB_EDIT_WITHOUT_LOGIN=true` gives the same to
whoever reaches the page, and is off unless the owner sets it. The destination and its keys stay in the
environment. The README says where to keep the
UI (your tailnet, your LAN or behind your proxy's authentication); a report that assumes the
UI is on the open internet is still welcome.

## Reporting a vulnerability

Report it privately through GitHub: the *Security* tab of the repository, *Report a
vulnerability*, or https://github.com/EduOnieva/remotebackups/security/advisories/new.
Please do not describe it in a public pull request. Expect an answer within a week.

## Supported versions

The newest release only: `latest`, which is also the newest `X.Y` tag. A fix ships as a new
release, and the weekly rebuild of the release tags picks up Alpine's fixes for the image's
system packages on its own. A security fix of a Python package that is a patch update is
merged and published by itself, as soon as the tests pass on it.

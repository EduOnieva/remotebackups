# Security

remotebackups holds an SSH private key and starts rsync with it. Its web UI keeps no accounts
of its own: it is open, or locked with one shared token (`WEB_TOKEN`), with a sign-in at your
own OpenID Connect provider, or both. The README says where to keep the
UI (your tailnet, your LAN or behind your proxy's authentication); a report that assumes the
UI is on the open internet is still welcome.

## Reporting a vulnerability

Report it privately through GitHub: the *Security* tab of the repository, *Report a
vulnerability*, or https://github.com/EduOnieva/remotebackups/security/advisories/new.
Please do not describe it in a public pull request. Expect an answer within a week.

## Supported versions

The newest release only: `latest`, which is also the newest `X.Y` tag. A fix ships as a new
release, and the weekly rebuild of the release tags picks up Alpine's fixes for the image's
system packages on its own.

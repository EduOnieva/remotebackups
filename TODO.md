# To do

Work that is decided but not started, and ideas that are not decided. Done items move to
the changelog.

## Next


## Ideas

### V2: needed

- **Drop `DAC_OVERRIDE`.** Try the container with `DAC_READ_SEARCH` only. Reading the sources needs only that one. Find what writes need `DAC_OVERRIDE` (probably the tool's own config or log folder, when it belongs to another user). If that folder can belong to root, remove `DAC_OVERRIDE` from the example compose file and from the documentation. Test: a full run and a dry run end without a permission error, and the page still saves its settings.

- **Sign in with an OpenID Connect provider, by the tool itself.** Mine is Authentik. When it is set, a person who opens the page is sent to the provider, signs in there and comes back. No proxy lines and no extra container. Settings: the provider's address (read everything else from its discovery document), the client id, the client secret (also as a file, like the other secrets), and the page's own address for the way back. It must keep these things. A dashboard card still reads the API without a person: a second token that can only read, and can never start a run, delete, or change a setting. `WEB_TOKEN` keeps working as today, and it is the way in when the provider is down: the login page shows both. `/healthz` stays open. With nothing set, the page behaves as today. The checks of the sign-in (state, nonce, PKCE, the token's signature, issuer and audience) come from a maintained library, not from our own code. The session cookie is HttpOnly, Secure and SameSite=Lax, and how long a login lasts is a setting. The page shows who is signed in and has a sign-out. Optional, if it is cheap: only members of one named group may enter. The documentation gets an example for Authentik. You choose the settings' names and tell me the design before you write code.

### V3: improvements

- **Runs table.** First tell me how long runs are kept today, and where. Then: the runs table in pages, and a setting for how many runs are kept.

- **Edit the settings from the browser.** The general settings and the per-folder ones, and add, change and remove folder entries. The config file stays the one source, so I can still edit it over SSH: the page reads and writes that file. Look at how my other tool does it: https://github.com/EduOnieva/pdftunnel. It needs the sign-in of V2 first. It must keep these things. It is off unless switched on with one setting. Only a person signed in through the provider or with `WEB_TOKEN` may edit; the read-only token never. Every save is checked exactly like the file at start, and a file that would be refused is not written. A save is written in one piece, and the file before it is kept. A value that comes from the environment shows as fixed. No secret is shown. A save never changes a run that is going: it counts from the next run. Removing a folder entry removes the entry, not the copy on the destination, and the page says so.

- **The folder in the log.** Put the folder entry's name in front of every log line of a run. Today I cannot see which folder a line belongs to.

- **One switch for "never delete".** A general setting, also as an environment variable: this instance never deletes. No delete button on the page, `run-once --delete` is refused, and a folder with the mirror setting is refused when the configuration is read. Tell me first how it relates to `allow_delete`: I want one switch for this, not two.

- **Files vanished while copying** (rsync's code 24) is a warning with one retry of that folder, not a failed folder. If the retry ends the same way, it stays a warning. The message then says warning, not failure.

- **No reach check while the tool's own run is going.** The page said "Reachable: no" in the middle of a run. And the page "Destinations" names `-no-lock` beside `rrsync -wo`: that was the cause on my NAS.

- **A dry run ends with a count per folder:** files that would be sent, files that would be deleted, and a total. I counted by hand and got it wrong once.

- **Unhealthy when the copies stop.** The container turns unhealthy when the last good run is older than a set time; the default is 26 hours, for a nightly schedule. A container that has not reached its first scheduled run is healthy. A run counts as good when no folder failed; warnings do not count against it. `/healthz` stays open.

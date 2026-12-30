# Experimental Mode

Goal is to try new things and get feedback from users without breaking existing behavior.

Anything in this section can change without backward compatibility or even completely removed.

DANGER ZONE: Code may not work as expected.

## Advanced Data Protection (`--adp-web-access`)

Opt-in support for accounts with Advanced Data Protection (ADP). After signing in, icloudpd replays the consent sequence icloud.com uses to unlock protected photos. See [ADP](docs/authentication.md#adp) for setup.

- Requires `Access iCloud Data on the Web` to be enabled on the account
- icloudpd sends an approval request to your Apple devices and waits up to 2 minutes for it
- Tested by its author on a real ADP account; the test suite only covers simulated responses. Please report how it works for you in [#687](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/687)
- Apple only keeps the approval valid for a while: a run two hours later asked again ([#1600](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1600)), so unattended runs are not possible at the moment

## Security keys (FIDO)

Sign in with a security key, see [FIDO](docs/authentication.md#fido). Only tested on Linux, see [#583](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/583).

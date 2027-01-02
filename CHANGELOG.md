# Change log

## Unreleased

- fix: when files could not be downloaded, the last message of the run says how many, instead of "All photos and videos have been downloaded"; the exit code is still 0
- feat: `--login-confirmation webui` asks for confirmation in the Web UI before signing in to iCloud, so MFA requests only arrive when expected
- fix: when a run fails, for example because Apple refuses the sign-in, the web UI and `--webui-api` now say why; they kept showing the result of the run before
- fix: when a run with `--only-print-filenames` failed, it ended with exit code 1 without saying why; the last errors now go to stderr, and stdout still only has the file names
- fix: `--set-exif-datetime` stopped the whole run when a downloaded JPEG had an EXIF value of the wrong type or without content (`TypeError`, `IndexError` or `UnboundLocalError` from piexif); such files are now skipped for EXIF, like other unreadable EXIF data
- fix: `--notification-script ./notify.sh` runs the script in the current folder on Linux and macOS; it used to be searched only in `PATH`, so the notification failed with "No such file or directory"
- docs: `--adp-web-access` doesn't ask for approval only the first time: Apple ends the approval after a while, so unattended runs with Advanced Data Protection are not possible at the moment [#1600](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1600)
- fix: pressing Cancel in the web UI just after a run ended no longer cancels the next run of `--watch-with-interval`
- fix: during a run with `--until-found` the web UI shows the number of photos checked and the Cancel button, instead of the last message of the previous run

## 1.37.1 (2026-12-29)

- note: if you upgrade from 1.36.2 or older and use `--auto-delete`, first read the [notes of 1.37.0](https://github.com/icloud-photos-downloader/icloud_photos_downloader/releases/tag/v1.37.0): auto-delete can start deleting local files on accounts where it was skipped until then
- fix: a failed sign-in could be repeated without a pause, mostly with the web UI, which can get the Apple Account locked. If Apple refuses a password from the keyring or `--password`, icloudpd doesn't send it again in that run; the web UI asks for the right one, and the keyring gets it. After a lost connection while a password or code from the web UI is checked, it asks again. Other failed sign-ins now end the run instead of being repeated right away; `--watch-with-interval` tries again at the next interval
- fix: on Windows, `--xmp-sidecar` wrote no `.xmp` for a photo dated before 1970 (a scanned photo) and warned "Could not render XMP sidecar"; on all systems, a creation date in iCloud that can't be represented is now left out of the `.xmp` instead of preventing it. With `--delete-after-download` or `--keep-icloud-recent-days`, these photos stayed in iCloud because of the missing `.xmp`; they are now deleted there like any other photo
- fix: signing in with a security key crashed with "No such file or directory: ... public_suffix_list.dat" in the packaged versions (downloaded program, Docker, PyPI, npm), because the file was missing from the build [#1589](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1589)
- fix: `npx icloudpd` returns the exit code of icloudpd, and no longer prints a Node.js stack trace with the whole command line, including `--password`, when icloudpd ends with an error

## 1.37.0 (2026-12-27)

- behavior change: **`--auto-delete` can start deleting local files on accounts where it was skipped until now.** When iCloud counts more items in Recently Deleted than it lists, every run ended with "Skipping auto-delete: incomplete or changing Recently Deleted listing"; this is fixed, so auto-delete now does its work there. Local files of photos you deleted from iCloud in the meantime are then **deleted permanently, not moved to a trash folder**, some possibly on the first run after upgrading and others one complete run later. If you don't want that, remove `--auto-delete` before you upgrade. To check first, run your usual command with 1.37.0 and `--dry-run`: the lines with "Would delete" show what the next run deletes. Do that again after the first normal run, because more files can be due by then. The safety rules are the same: only files icloudpd tracked and that haven't changed, of photos that were missing from two complete runs in a row and that iCloud lists in Recently Deleted. Files of items iCloud doesn't list are kept [#1562](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1562)
- behavior change: on the accounts that return the first item again for positions after the last one, a download no longer fails with "the listing ended early"; it warns that the counts don't match and exits with code 0 [#1562](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1562)
- behavior change: with `--xmp-sidecar`, `--delete-after-download` and `--keep-icloud-recent-days` keep an item in iCloud when its XMP can't be read or written, when the `.xmp` is a link to an empty or missing file, or when two items need different metadata in the same file. The warning says how to fix an unreadable file. A connection error during an iCloud deletion ends the run with exit code 1 [#1569](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1569)
- behavior change: with `--password-provider webui`, the notification email or script is now sent when the web UI starts waiting for the password; it used to be sent only after the password was entered. The email says what to enter in the web UI, and with `--mfa-provider webui` the code that follows no longer sends a second one
- fix: signing in always failed with "Check the account information you entered and try again" (`-20101`) for about 1 in 256 accounts, also with the right password: those whose sign-in salt starts with a zero byte [#1583](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1583)
- feat: add `--webui-url` to set the address where you open the web UI, for example `http://nas.local:8080`; the notification email then includes it as a link when the password or code is entered in the web UI
- feat: with `--dry-run`, a `--delete-list` line for a JPEG that is not found but is slightly larger than a photo with the same name and date names that photo and its size in iCloud, as a hint to check (it may be the same photo changed by `--set-exif-datetime`, or a different one); it is never deleted [#1537](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1537)
- fix: `--delete-list` matches files named with their size as suffix by `--file-match-policy name-size-dedup-with-suffix` (`IMG_0001-123456.JPG`), only when the suffix is the asset's own size [#1537](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1537)
- fix: when two items share one `.xmp` file but have different metadata, the result no longer depends on the order in which iCloud lists them; icloudpd warns once and uses the item with the lowest asset record name seen in the run [#1569](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1569)
- fix: `--auto-delete` keeps the local files of an item whose `.xmp` can't be read; other items are still cleaned up
- fix: `--username=me@example.com` and `-ume@example.com` start a user configuration like `--username me@example.com` does; the first one was refused as "unrecognized arguments", and a later one replaced the user before it instead of adding another
- fix: with more than one `--album`, "Downloading N ..." in the log, the progress bar and the web UI count the photos of the current album; they used the total of all albums for each one, so the progress stopped before 100 % and started again
- fix: with `--log-level error`, a run that ends because iCloud can't be reached or refuses the request, or because of a wrong two-factor code, now logs the reason; it used to end with exit code 1 and no message
- fix: when `--auto-delete` is skipped because the Recently Deleted listing doesn't match iCloud's count, the warning now says which check failed and with which numbers (counted and listed items, a count that changed while listing, or repeated items) [#1562](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1562)
- chore: with `--log-level debug`, a listing that ends early now logs what iCloud returned on the page where it stopped (record types) and whether asking again found an asset or failed [#1562](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1562)
- feature: a `--delete-list` line `path:FILE` deletes the asset that the `--auto-delete` record in `--directory` has for that local file, without matching name, size or date; files the record can't vouch for (not recorded, missing or changed since) are reported and skipped [#1556](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1556)

## 1.36.2 (2026-12-12)

- fix: signing in now sends the `X-Apple-Frame-Id` header; without it, Apple has answered the first sign-in step with "503 Service Temporarily Unavailable" since December 2026 ("Apple iCloud is temporary refusing to serve icloudpd") [#1557](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1557)
- fix: downloads are read in 16 KiB chunks instead of 1 KiB, so a large video no longer goes through the write loop once per kilobyte; the downloaded files are unchanged, and a connection that drops still resumes from the partial file
- chore: the `arm32v7` Linux builds set up QEMU when the ARM64 runner cannot run 32-bit ARM code, instead of failing at random with `exec format error`

## 1.36.1 (2026-12-11)

- fix: when two Live Photos have the same name without an extension in iCloud, the video of the second one is now saved too, with its size in the name; it used to be skipped as already downloaded, so `--delete-after-download` and `--keep-icloud-recent-days` could delete it from iCloud without a local copy. With a dot in a folder name (`my.photos`), it was saved in a new folder next to it (`my-123.photos`); videos already saved there stay there
- fix: an asset whose `assetDate` is outside the representable date range now counts as having no creation date, like a missing one; it used to fall back to 1970 while still counting as dated, so `--keep-icloud-recent-days` could delete it from iCloud as a 1970 photo, and a pre-1970 date (a scanned photo) no longer raises `OSError` on Windows
- fix: the sign-in requests and responses in the debug log no longer show the Apple ID, iCloud email aliases, two-factor codes, device names and some cookies and tokens. Other log lines, such as `Processing user`, still show the username
- fix: an `ATOMIC_ERROR` from iCloud during the indexing check now uses up one of the 15 attempts instead of ending the run; if every attempt ends that way, the run still stops with that error [#1387](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1387)
- fix: an asset that iCloud lists without an original version (damaged or never fully uploaded) no longer fails with `KeyError` and an `icloudpd-photo-error.json` file when several sizes, or sizes other than `original`, are requested: a requested size that doesn't exist is logged and skipped, and one that does exist is downloaded. `--delete-after-download` and `--keep-icloud-recent-days` still keep the asset in iCloud while a requested size is missing. With `--size original`, an `adjusted` or `alternative` version downloaded without its original always gets its suffix (`IMG_1-adjusted.JPG`), so it never takes the original's name
- fix: a correct two-factor code entered in the web UI (`--mfa-provider webui`) no longer ends with a "Failed to change status" error and a second sign-in
- fix: align the skipped-pruning warning message ("Skipping orphan pruning: ...") and add `versionchanged` notes for `--prune-orphans` with `--ignore-indexing-state` [#1507](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1507)
- docs: `SIZE` in a `--delete-list` line is the size of the original in iCloud; a file changed by `--set-exif-datetime` is larger and does not match [#1537](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1537)
- chore: the pull request template, `AGENTS.md` and CONTRIBUTING ask for descriptions, commit messages and comments in English
- chore: the pull request description check also accepts answers without the bold and with slightly different wording of the questions
- chore: pull requests that change signing in, downloading, file names, deleting or pruning now need to show a test with a real iCloud account, or say why it can't be tested

## 1.36.0 (2026-12-09)

- behavior change: `--auto-delete` tracks files by iCloud asset ID and deletes unchanged, uniquely owned files only after two complete scans without that ID and confirmation in Recently Deleted. The first complete run hashes existing files matched to active assets and deletes nothing. Limited or filtered runs (including `--recent`, `--until-found` and `--skip-screenshots`) still download but skip cleanup. Cron jobs using these filters stop deleting local files. Local copies of assets already gone from iCloud before the baseline stay on disk. Files already deleted locally by an earlier version stay deleted [#1375](https://github.com/icloud-photos-downloader/icloud_photos_downloader/pull/1375)
- behavior change: an owner's own shared library is served through the private endpoint's zone list (the shared endpoint only lists libraries you were invited to), so a `SharedSync` zone found there was classified as private and `--prune-orphans` was skipped for it; it is now classified as a shared library regardless of which endpoint served it, and its albums are still listed. For owners who already run `--prune-orphans --library SharedSync-…`, the first run after this change writes the baseline and later runs start quarantining; a `--prune-orphans-adopt-existing` left in the configuration will quarantine unmatched files on the first run, so try it with `--dry-run` first
- behavior change: with `--skip-live-photos`, `--delete-after-download` keeps Live Photos in iCloud, since their video isn't downloaded (with a startup warning and a debug line per kept Live Photo); to have them deleted, drop `--skip-live-photos`
- behavior change: negative values for `--recent`, `--until-found`, `--keep-icloud-recent-days`, `--delete-list-max` and `--watch-with-interval`, and out-of-range `--smtp-port` values (including `0`, which used to fall back to smtplib's default port) are now rejected before signing in (a negative `--recent` crashed, a negative watch interval busy-looped without waiting, and a negative keep-days value deleted like 0); `--watch-with-interval 0` still means no watch mode, and the wait between watch runs is now the full interval (an interval of 1 used to wait nothing)
- behavior change: `--ignore-indexing-state` can now be combined with `--prune-orphans`; pruning still runs when iCloud's indexing check failed on a missing `CPLContainerRelation` index, and is skipped with a warning for that run when iCloud kept reporting `RUNNING` [#1507](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1507)
- behavior change: on Windows only, a saved filename whose stem is a reserved device name (e.g. `CON.HEIC`, `aux.png`, `COM1.mov`) now gets a trailing underscore (`CON_.HEIC`) so it can be stored and matched on later runs; version and live-photo names that are already valid there (e.g. `CON-medium.JPG`, `CON_HEVC.MOV`), names made usable by `--file-match-policy name-id7` (e.g. `CON_QVpTNGN.jpg`), and all names on other platforms are unchanged
- feat: `--live-photo-size adjusted` downloads the edited video of an edited Live Photo, which apps that pair by ContentIdentifier (Immich, for one) can match to the edited still [#1100](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1100)
- feat: `--mfa-no-auto-push` skips the automatic sign-in prompt that the console 2FA flow sends to trusted Apple devices before asking for the code, so a code sent by SMS does not also pop up on a device [#1384](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1384)
- fix: a correct SMS code that Apple answers with HTTP 409 and `securityCode.valid: true` is now accepted (the sign-in used to fail as a wrong code); `valid: false`, `tooManyCodesValidated` and `securityCodeLocked` are still rejected [#1384](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1384)
- fix: `--until-found` now resets its counter when a Live Photo's video part is missing instead of counting the asset as already downloaded and stopping early; `--only-print-filenames` also skips printing deduplicated Live Photo videos that already exist on disk
- fix: `--delete-after-download` no longer deletes an asset from iCloud when a requested size failed to download, a `--force-size` size is missing, or a Live Photo lacks the requested `--live-photo-size` video (logging a warning when kept); when a Live Photo's still was already on disk and its video finishes downloading in the current run, all requested files are now present so the asset is deleted from iCloud
- fix: only the library that is used has its indexing state checked (so `--library SharedSync-…` runs even while `PrimarySync` is still indexing, and `--list-libraries` skips indexing checks), and the indexing error message names that library [#1511](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1511)
- fix: `--delete-list` now tracks matching assets by their unique `CPLAsset` record ID instead of the shared `CPLMaster` ID (so duplicated assets sharing one master are treated as ambiguous rather than deleting one silently, and separate lines for distinct-date assets sharing a master are both found instead of colliding in `seen`), and handles assets missing `resOriginalRes` without crashing with `KeyError` (logging a warning and treating any matching damaged asset as ambiguous rather than deleting an intact asset)
- fix: XMP sidecars now preserve `0.0` `GPSLatitude` and `GPSLongitude` values instead of omitting them, and leave out undecodable `captionEnc`/`extendedDescEnc` fields instead of aborting the whole sidecar
- fix: `--help` described `--skip-live-photos` as not downloading Live Photos at all; it skips only their video part, as the reference docs say [#1298](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1298)
- fix: XMP sidecars drop characters that XML cannot represent (such as control characters in a caption or keyword) instead of writing a sidecar that no XML parser can read
- fix: a `.part` file that already holds the whole file (the run was killed after the last byte arrived but before it was renamed) is now saved as the downloaded file instead of resuming past its end, which iCloud answers 416 on every run so the file was never saved; a `.part` file longer than the file itself is discarded with a warning and downloaded again
- fix: sign-in failed with "Failed to initiate srp authentication" and `-900007` for accounts where Apple refuses the first attempt; icloudpd now sends it once more with a new key, as the browser does [#1499](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1499)
- fix: a complete listing was reported as "iCloud listed only X of Y items" with exit code 1 when iCloud's count includes items it doesn't list; icloudpd now asks iCloud again where the listing stopped and at the last counted position, and only reports an error when more items come back [#1523](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1523)
- fix: `--skip-created-before`/`--skip-created-after` intervals with trailing garbage (e.g. `20days`, `20dfoo`) are now rejected instead of being silently read as `20d`
- chore: the release notes also list every pull request with its author and the new contributors
- chore: a pull request template with three questions (tested against a real iCloud account, touches downloading or deleting, AI tool used), a check that they're answered, and `AGENTS.md` (with `CLAUDE.md` pointing to it) for AI coding tools [#1493](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1493)

## 1.35.0 (2026-11-27)

- chore: the docs workflow asks for the Pages permissions it needs, now that the default workflow token is read-only
- feat: `--delete-list FILE` (with `--delete-list-max`) deletes from iCloud the assets listed in a file (name, size and date), checks everything before signing in, rejects watch mode and options it would ignore, and exits with 1 when an entry is not found, ambiguous or refused; lines without a date need `--delete-list-allow-undated`
- fix: `--ignore-indexing-state` also continues when iCloud's indexing check answers FAILED with an error that consists only of `CKCloudDBException:No index with requested name: CPLContainerRelation…` (alone or between RUNNING answers); on such accounts the check never finishes, but the listing doesn't use that index, so the library lists completely; the end of the run then says, at INFO level, that the option is needed on every run instead of suggesting a run without it; a FAILED answer with any other error still stops the run, and the debug lines of the indexing check, including the last one, now show iCloud's error [#1361](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1361)
- fix: resumed downloads that return full file don't corrupt image anymore
- feat: add opt-in `--webui-api`, a read-only JSON status API (`/api/status`, `/api/activity`) on the WebUI server for other programs to follow what icloudpd does; off by default [#1428](https://github.com/icloud-photos-downloader/icloud_photos_downloader/pull/1428)
- fix: when Apple refuses the start of the sign-in, icloudpd reports Apple's message instead of crashing with `KeyError: 'salt'` [#1499](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1499)
- fix: installing from source (`pip install` from git or the sdist) includes the web UI's pages and assets, so the web UI no longer answers with an error 500
- fix: a downloaded file is only saved when it has the size iCloud reports for it; otherwise it is removed and downloaded again on the next run, so a broken file is never skipped as already downloaded [#116](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/116) [#1493](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1493)
- fix: the indexing check of the primary library runs once per run instead of twice, which halves the wait when iCloud keeps answering RUNNING or FAILED [#1361](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1361) [#1387](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1387)
- feat: add `--screenshot-directory` and `--video-directory` to download screenshots and videos into separate directories [#1494](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1494)

## 1.34.0 (2026-11-21)

- feat: add `--skip-screenshots` to leave out screenshots [#1386](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1386)
- feat: add `--exclude-filename` to skip assets by filename pattern [#1259](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1259)
- feat: add `--temp-suffix` to change the suffix of temporary download files, e.g. for WebDAV mounts that refuse `.part` [#1288](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1288)
  - `.part` files left by interrupted downloads before the suffix was changed are not resumed or removed; delete them by hand
- feat: add `--xmp-sidecar-only` to write the XMP sidecars without downloading the photos and videos [#1265](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1265)
- feat: add `--webui-host` to choose the address the web UI listens on, for example `127.0.0.1` to allow access from this computer only; the default `0.0.0.0` keeps the current behavior
- feat: add opt-in `--ignore-indexing-state` to continue, with a warning, when iCloud keeps reporting the library as still indexing; the end of the run then says that the listing may be incomplete instead of "All photos and videos have been downloaded"; it can't be combined with options that delete [#1387](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1387)
- feat: `--live-photo-directory` downloads the video part of Live Photos to a separate directory, with the same folder structure as `--directory` [#94](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/94)
- fix: `--log-level` now also applies to the bundled iCloud library, so `debug` shows its debug lines (e.g. the indexing state retries) and `error` quiets its warnings; the per-request lines with response headers and session tokens stay out of the output [#1488](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1488)
- fix: a refused sign-in is now one readable `ERROR` line with Apple's message and code instead of a Python tuple with raw JSON, with hints when Apple refused the password [#1348](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1348) [#1240](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1240)
- fix: accounts whose photo library Apple moved from the `PrimarySync` zone to another zone, such as `PrimarySync1`, failed with `ZONE_NOT_FOUND`; icloudpd now looks up that zone when `PrimarySync` doesn't exist (based on #1367 by @tural-ali) [#1361](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1361)
- chore: the release workflow can publish to npm with trusted publishing (OIDC) once it is set up on npmjs.com, so no npm token is needed; until then it publishes with the `NPM_TOKEN` secret as before [#1446](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1446)
- chore: publish to PyPI with trusted publishing from a job in `create-release.yml` that uses the "release" environment, instead of a password in the repository secrets; the Docker Hub and npm jobs use that environment too

## 1.33.1 (2026-11-17)

- fix: an asset that iCloud lists without an original version stopped the whole run with `KeyError: <AssetVersionSize.ORIGINAL: 'original'>` when downloading originals (the default), so nothing past it was ever downloaded; it is now logged and skipped like a missing `--force-size` size [#926](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/926) [#1261](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1261)
- fix: "IOError while writing file" always guessed "You might have run out of disk space" and hid the actual error; it now shows the error from the system, e.g. `[Errno 28] No space left on device` [#1288](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1288)
- fix: `--until-found` counted files instead of photos, so with more than one `--size` (e.g. `--size original --size medium`) each photo counted once per size and the run stopped before it had found X already downloaded photos
- fix: `--auto-delete` didn't delete the local Live Photo video of a photo deleted in iCloud when it was downloaded with `--live-photo-size medium` or `thumb`; it looked for `IMG_1234.MOV` instead of `IMG_1234-medium.MOV` or `IMG_1234-thumb.MOV`
- fix: with `--xmp-sidecar`, the sidecar of an adjusted photo (`--size adjusted`) had the orientation of the original, so apps that read it rotated the already upright photo a second time; the adjusted sidecar no longer has the orientation [#1080](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1080)
- fix: `--keep-icloud-recent-days` with `--skip-live-photos` deleted Live Photos from iCloud, including their video that was never downloaded; they are now kept in iCloud, with a warning at startup
- fix: `--only-print-filenames` with more than one `--album` only printed the files of the first album
- fix: `--keep-icloud-recent-days 0` together with `--delete-after-download` was not rejected like other values of `--keep-icloud-recent-days`
- fix: `icloudpd --help` in a terminal only showed the section headers and no options (1.33.0, built with Python 3.15, whose argparse colors the help) [#1474](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1474)
- fix: the Web UI status page showed the `--smtp-password` in plain text to anyone who could open the Web UI; passwords are no longer shown there
- fix: `--dry-run` with `--keep-icloud-recent-days` re-reads the same page forever [#1480](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1480)

## 1.33.0 (2026-11-03)

- feat: add explicit one-time `--prune-orphans-adopt-existing` to bootstrap dedicated flat, original-size shared-library mirrors; current filenames are retained regardless of size changes, and unmatched media is quarantined [#1350](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1350)
- feat: add opt-in `--prune-orphans` for shared libraries, moving only unchanged tracked downloads to a recoverable quarantine when their photos disappear; existing untracked files are preserved and pruning problems warn without failing downloads [#1350](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1350)
- feat: sign in with a security key (FIDO, e.g. YubiKey) on accounts that use them instead of six-digit codes [#583](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/583)
- fix: `--skip-created-before`/`--skip-created-after` dates are read in the same time zone icloudpd uses for folders and EXIF dates; they used the system clock's zone, which differs on Windows when `TZ` is set
- fix: reject `--skip-created-before` later than `--skip-created-after` instead of silently skipping all assets [#1370](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1370)
- fix: executables always exit with code 0, even after errors [#1372](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1372)
- fix: the `macos-amd64` binary in 1.32.3 was built for Apple Silicon and didn't run on Intel Macs (`bad CPU type in executable`), and the macOS wheel and npm `darwin-x64` package contained the same binary; the macOS binaries are now built on Apple Silicon (`macos-arm64`, new) and Intel (`macos-amd64`), each wheel and npm package gets the matching one [#1352](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1352)
- fix: `icloud` and `icloudpd` crashed with `ZoneInfoNotFoundError` on systems without a time zone database (e.g. minimal containers such as `ubuntu:xenial`); the time zone data is now included through the `tzdata` package [#1400](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1400)
- fix: when iCloud's photo listing ended early (an empty page before the end), the run still ended with "All photos and videos have been downloaded"; the number of listed items is now compared with the count iCloud reports, and a shorter listing is reported as an error with exit code 1 [#1390](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1390)
- fix: assets sharing one original (e.g. created with Photos' "Duplicate") were skipped while their neighbour was listed twice, so the download count did not match iCloud's [#1393](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1393)
- fix: with `--set-exif-datetime`, a JPEG that got its date written was downloaded a second time on the next run as `IMG_1234-<size>.JPG`, because writing the date made it slightly larger than in iCloud; a file that is at most 1 KB larger and holds exactly the date icloudpd would write is now recognised as the same photo [#380](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/380)
- fix: retry the library indexing state check before failing with "Apple iCloud Photo Library has not finished indexing yet" [#1387](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1387)
- fix: the `Date` header of the 2FA expiry email wasn't valid (`31/01/2026 08:00`, no time zone), so mail clients could sort it under the wrong date; it is now an RFC 5322 date such as `Sat, 31 Jan 2026 08:00:00 +0000`
- fix: `--live-photo-size thumb` stopped icloudpd at startup with `ValueError: 'thumb' is not a valid LivePhotoVersionSize`; it now downloads the small Live Photo video, named with a `-thumb` suffix
- fix: `KeyError: 'dsInfo'` when the saved session is no longer valid and no password is available; icloudpd now reports a login error and exits with code 1 [#1363](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1363)
- fix: `--cookie-directory` pointing into a folder that doesn't exist yet (e.g. `~/icloudpd/cookies` without `~/icloudpd`) failed with `FileNotFoundError`; the missing folders are now created
- fix: the `icloud` tool crashed with `KeyringLocked` when the system keyring is locked or unavailable; it now warns and asks for the password, like `icloudpd` since [#1032](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1032)
- fix: the `icloud` tool asked for a 2FA code without telling Apple to send one, so no code arrived on trusted devices; it now triggers the push like `icloudpd` [#1366](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1366)
- fix: a locked or unavailable system keyring (e.g. on a headless Linux machine) crashed login with `KeyringLocked`; icloudpd now logs a warning and tries the next password provider [#1032](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1032)
- fix: `--xmp-sidecar` stopped the whole run when an asset had adjustment, keyword or location data in an unexpected format (`zlib.error`, `JSONDecodeError`, `InvalidFileException`); such fields are now left out of the sidecar, and any other sidecar error is logged as a warning [#1063](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1063) [#1056](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1056) [#1277](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1277)
- fix: `--set-exif-datetime` stopped the whole run when a downloaded JPEG had a truncated or malformed EXIF block (`struct.error` from piexif); such files are now skipped for EXIF, like other unreadable EXIF data [#1431](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1431)
- fix: `--set-exif-datetime` never wrote the `DateTime` tag: it was put in the thumbnail IFD, which is dropped when there is no thumbnail; it now goes in the main IFD, next to `DateTimeOriginal` and `DateTimeDigitized`, which were already written
- fix: a download that stopped halfway (e.g. a dropped connection on a large video) was saved cut off and without an error, and never downloaded again; the rest is now requested from where it stopped, and if that fails the partial file is kept as `.part` and resumed on the next run [#1311](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1311)
- fix: a download that couldn't connect to iCloud (`Cannot connect to Apple iCloud service`) ended the whole run; that file is now skipped with an error and the run continues, and it is downloaded again on the next run
- fix: `--list-albums` and `--album` missed albums when iCloud returned the album list in more than one page; the following pages are now fetched too
- feat: albums in folders are listed by `--list-albums` and can be downloaded with `--album`, named by their path, e.g. `--album "Trips/2024/Italy"`; folders themselves are no longer listed as albums, since selecting one downloaded nothing [#482](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/482) [#1071](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1071)
- fix: JPEG XL photos (and other image types icloudpd didn't know, such as WebP, GIF, TIFF and AVIF) were treated as videos, so `--skip-videos` skipped them and `--skip-photos` downloaded them [#1385](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1385)
- fix: with `--file-match-policy name-id7`, the `-adjusted` and `-alternative` files didn't get the id suffix, so assets with the same name (e.g. two `IMG_1234.JPG` from different cameras) wrote to the same `IMG_1234-adjusted.JPG`; they are now named like `IMG_1234_QVpTNGN-adjusted.JPG`. The same applies to names with non-ASCII characters, which now get the same cleaning as the original. Existing adjusted and alternative files keep their old name, and the new name is downloaded once [#1249](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1249)
- fix: `--auto-delete` looked for local files without the file match policy and filename cleaner, so with `--file-match-policy name-id7` (or names with non-ASCII characters) it didn't delete the local copies of photos deleted in iCloud
- fix: `--auto-delete` combined with `--keep-icloud-recent-days` deleted the local copies of the assets `--keep-icloud-recent-days` had just moved to Recently Deleted; the combination is now rejected, like `--delete-after-download` with `--keep-icloud-recent-days` [#1272](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1272)
- chore: update dependencies, including urllib3 1.26 → 2.8 and requests 2.34
- fix: `--use-os-locale` crashed with `locale.Error: unsupported locale setting` when `LANG`/`LC_ALL` names a locale that isn't installed; icloudpd now warns and continues with the default locale [#1400](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1400)
- chore: run the npx (apt) and npm/npx (apk) compatibility tests for arm64 and arm/v7 on Arm runners; on x64 runners their Arm containers couldn't start, so the compatibility table reported them as failing without testing them [#1400](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1400)
- chore: run the Linux compatibility tests as one job per test kind and architecture (376 → 73 jobs per full build) and move CI to ubuntu-24.04; see [.github/workflows/README.md](.github/workflows/README.md)
- chore: compatibility report: skip images that only exist for another platform instead of reporting them as failing, stop testing the musl binary on glibc distributions (it can't run there), and include the time zone and locale table in the release notes [#1400](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1400)
- chore: the compatibility tests now cover the releases that still get free security updates, plus a year of grace after that ends: Debian 11 (binary only) to 13, Ubuntu 22.04–26.04 and Alpine 3.20–3.24. Older, end-of-life releases are no longer tested [#1400](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1400)
- chore: CI cancels superseded runs, has a timeout on every job, and generates only the test locales it needs instead of installing `locales-all`
- fix: `--keep-icloud-recent-days` deleted photos from iCloud even when they failed to download, with `--only-print-filenames` when nothing was downloaded, or with `--force-size` when the size did not exist; photos are now only deleted when every requested file (including the live photo video) is present locally [#1312](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1312)
- fix: warn at startup when `--keep-icloud-recent-days` is combined with `--recent` or `--until-found`, since assets the run doesn't reach are not deleted from iCloud
- fix: the Web UI reopened the first user configuration and closed the others every time the status refreshed (every 5 seconds), so the other configurations couldn't be read; opened and closed panels now stay that way [#1282](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1282)
- fix: `--keep-icloud-recent-days` deleted assets that have no creation date in iCloud, because their date fell back to 1970; they are now kept, with a warning
- fix: when iCloud refused to delete a photo with `TRY_AGAIN_LATER` ("Sync zone CAS Op-Lock failed"), `--keep-icloud-recent-days` and `--delete-after-download` ended the whole run; that photo is now left in iCloud and the run continues [#1283](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1283)
- fix: bump certifi to 2026.10.23; earlier versions bundle emSign root CAs with compromised intermediate keys ([GHSA-6q48-6c7w-9gw2](https://github.com/advisories/GHSA-6q48-6c7w-9gw2))
- feature: support Python 3.14 and 3.15; drop Python 3.10, which reached end of life. Binaries and Docker images are built with Python 3.15
- note: on Linux, photos dated before year 1000 now go into zero-padded year folders (e.g. `0005/01/01`), the same as on macOS and Windows
- note: the musl binaries (and the musl wheels that contain them) need musl 1.2.5 or newer, i.e. Alpine 3.20+, since 1.32.3; this is now documented [#1400](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1400)
- feat: add `--adp-web-access` to download from accounts with Advanced Data Protection (ADP) [#687](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/687) [#1024](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1024)

## 1.32.3 (2026-05-29)

- fix: restore 2FA for Apple's updated auth flow (2026+) [#1322]https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1322
- fix: Update staticx to 0.14.2 with --no-build-isolation to resolve pkg_resources and SCons build failures on Python 3.13/Trixie
- fix: Update Dockerfile.build-musl Alpine base from 3.19 to 3.23 to resolve Cargo lock file version 4 incompatibility

## 1.32.2 (2025-09-01)

- fix: HTTP response content not captured for authentication and non-streaming requests [#1240](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1240)
- fix: `--only-print-filenames` downloads live photo video files during deduplication [#1220](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1220)

## 1.32.1 (2025-08-30)

- fix: KeyError when downloading photos with --size adjusted --size alternative options [#926](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/926)

## 1.32.0 (2025-08-29)

- feat: support multiple user configurations in single command [#1067](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1067) [#923](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/923)

## 1.31.0 (2025-08-20)

- fix: OOMing on large downloads [#1214](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1214)
- feat: support downloading from multiple albums [#738](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/738) [#438](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/438)

## 1.30.0 (2025-08-17)

- feat: resume interrupted downloads [#968](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/968) [#793](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/793)
- feat: add `--skip-photos` filter [#401](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/401) [#1206](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1206)

## 1.29.4 (2025-08-12)

- fix: failed auth terminate webui [#1195](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1195)
- fix: disable raw password auth fallback [#1176](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1176)

## 1.29.3 (2025-08-09)

- debug: dump auth traffic in case of a failure [#1176](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1176)
- fix: transfer chunk issues terminate with error [#1202](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1202)

## 1.29.2 (2025-07-21)

- fix: emulating old browser and client version fails authentication [#1073](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1073)

## 1.29.1 (2025-07-20)

- fix: retries trigger rate limiting [#1195](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1195)
- fix: smtp & script notifications terminate the program [#898](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/898)

## 1.29.0 (2025-07-19)

- fix: connection errors reported with stack trace [#1187](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1187)
- feat: `--skip-created-after` to limit assets by creation date [#466](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/466) [#1111](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1111)
- fix: connecting to a non-activated iCloud service reported as an error
- fix: 503 response reported as an error [#1188](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1188)

## 1.28.2 (2025-07-06)

- chore: bump min python version 3.9->3.10
- fix: iCloud clean up with `--keep-icloud-recent-days` does not respect `--skip-*` params [#1180](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1180) 
- chore: replace build & test platform from retired windows-2019 to windows-2025
- Service Temporary Unavailable responses are less ambiguous [#1078](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1078)
- feat: re-authenticate on errors when using `--watch-with-interval` [#1078](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1078)
- feat: use stored cookies before attempting to authenticate with credentials

## 1.28.1 (2025-06-08)

- fix: UserWarning about obsoleted code [#1148](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1144) [#1142](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1148)

## 1.28.0 (2025-06-02)

- feat: `--skip-created-before` to limit assets by creation date [#466](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/466) [#1111](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1111)
- bug: `--watch-with-interval` does not process updates from iCloud [#1144](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1144) [#1142](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1142)

## 1.27.5 (2025-05-08)

- fix: HEIF file extension [#1133](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1133)
- fix: fix ignored photos with --delete-after-download or --keep-icloud-recent-days [#616](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/616)
- fix: timeout set to 30 seconds for HTTP requests [#793](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/793)

## 1.27.4 (2025-04-15)

- fix: broken pypi publishing [#1105](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1105)

## 1.27.3 (2025-04-14)

- feature: the icloud email username is now included in the email about 2sa authentication failing, for when an installation is configured for multiple icloud accounts.

## 1.27.2 (2025-03-29)

- fix: dates prior 1970 do not work on non linux [#1045](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1045)

## 1.27.1 (2025-03-16)

- fix: disambiguate whole photo collection from the album with `All Photos` name [#1077](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1077)

## 1.27.0 (2025-02-22)

- feature: list and download from shared libraries for invitee [#947](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/947)

## 1.26.1 (2025-01-23)

- fix: XMP metadata with plist in XML format causes crash [#1059](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1059)
- fix: missing 'isFavorite' in XMP metadata causes crash [#1058](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1058)
- fix: crash when downloading files with `--xmp-sidecar` caused by files having non-JSON adjustment data. [#1056](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1056)

## 1.26.0 (2025-01-13)

- feature: add `--keep-icloud-recent-days` parameter to keep photos newer than this many days in iCloud. Deletes the rest. [#1046](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1046)

## 1.25.1 (2024-12-28)

- chore: bump max/default python version 3.12->3.13
- chore: bump min python version 3.8->3.9
- fix: fallback to old raw password auth if srp auth fails [#975](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/975)

## 1.25.0 (2024-12-03)

- fix: failed to authenticate for accounts with srp s2k_fo auth protocol [#975](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/975)
- fix: failed to login non-2FA account for the first attempt [#1012](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1012)
- fix: log more information for authentication error [#1010](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1010)
- feature: add support for XMP files with `--xmp-sidecar` parameter [#448](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/448), [#102](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/102), [#789](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/789)

## 1.24.4 (2024-11-18)

- fix: deprecate macos-12 [#1000](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1000)
- fix: sms MFA dropping leading zeros [#993](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/993)

## 1.24.3 (2024-11-03)

- fix: crashes when no imagetype sent by Apple [ref](https://github.com/boredazfcuk/docker-icloudpd/issues/680)

## 1.24.2 (2024-11-02)

- fix: errors for accounts with salt started with zero byte [#975](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/975)

## 1.24.1 (2024-10-28)

- fix: accounts without 2fa are supported [#959](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/959)

## 1.24.0 (2024-10-25)

- fix: new AppleID auth with srp [#970](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/970)
- feature: when ran without parameters, `icloudpd` shows help [#963](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/963)
- fix: force_size should not skip subsequent sizes [#955](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/955)

## 1.23.4 (2024-09-02)

- fix: support plain text encoding for filename in addition to base64 [ref](https://github.com/boredazfcuk/docker-icloudpd/issues/641)

## 1.23.3 (2024-09-01)

- more debug added for parsing filenameEnc [#935](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/935) and [ref](https://github.com/boredazfcuk/docker-icloudpd/issues/641)

## 1.23.2 (2024-08-31)

- dump encoded filename in exception when there is an error in decoding it [#935](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/935) and [ref](https://github.com/boredazfcuk/docker-icloudpd/issues/641)

## 1.23.1 (2024-08-22)

- fix: use a-z for sms mfa index to disambiguate with mfa code with leading zeros [#925](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/925)
- fix: report proper error on bad `--folder-structure` value [#937](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/937)

## 1.23.0 (2024-07-25)

- feature: update webui and allow to cancel and resume sync
- deprecate linux 386 and arm v6 support
- add linux musl builds

## 1.22.0 (2024-07-12)

- feature: support for using locale from OS with `--use-os-locale` flag [#897](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/897)
- fix: swallow keyring errors [#871](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/871)

## 1.21.0 (2024-07-05)

- feature: add webui for entering password with `--password-provider webui` parameter [#805](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/805)
- feature: add webui for entering MFA code with `--mfa-provider webui` parameter [#805](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/805)
- fix: allow MFA with leading zeros [ref](https://github.com/boredazfcuk/docker-icloudpd/issues/599)

## 1.20.4 (2024-06-30)

- fix: SMS MFA [#803](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/803)

## 1.20.3 (2024-06-29)

- fix: release to PyPi [#883](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/883)

## 1.20.2 (2024-06-28)

- fix: match SMS MFA to icloud.com behavior [#803](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/803)

## 1.20.1 (2024-06-18)

- fix: keyring handling in `icloud` [#871](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/871)

## 1.20.0 (2024-06-16)

- feature: customize choice and the order of checking for password with `--password-provider` parameter
- feature: support multiple file naming and de-deplication policies with `--file-match-policy` parameter. Rel to [#346](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/346)

## 1.19.1 (2024-06-02)

- fix: KeyError alternative [#859](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/859)

## 1.19.0 (2024-05-31)

- fix: release notes [#849](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/849)
- fix: auto deletion when `--folder-structure` is set to `none` [#831](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/831)
- fix: Apple/Adobe DNG raw photos are recognised as images [#662](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/662)
- feature: support multiple `--size` parameter specifications in command line
- fix: file extensions for non-original version matching type of the asset in the version
- feature: support downloading adjusted files with `--size adjusted` parameter (portraits, edits, etc) with fallback to `original` [#769](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/769) [#704](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/704) [#350](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/350) [#249](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/249)
- feature: support for CR2,CR3,CRW,ARW,RAF,RW2,NRF,PEF,NEF,ORF raw image formats [#675](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/675)
- feature: support `--size alternative` for alternative originals, e.g. raw+jpeg, with fallback to `original` [#675](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/675)
- feature: add `--align-raw` param to treat raw in raw+jpeg as original, alternative (jpeg+raw), or as-is, default to as-is

## 1.18.0 (2024-05-27)

- feature: add parameter `--live-photo-mov-filename-policy` to control naming of video portion of live photos with default `suffix` for compatibility [#500](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/500)
- feature: add parameter `--keep-unicode-in-filenames` with default `false` for compatibility [#845](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/845)
- fix: avoid parsing json from empty responses [#837](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/837)

## 1.17.7 (2024-05-25)

- fix: keyring exception [#841](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/841)
- fix: delete iCloud asset in respective shared library [#802](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/802)

## 1.17.6 (2024-05-23)

- fix: missing exception [#836](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/836)

## 1.17.5 (2024-04-27)

- experimental: fix errors in npm packages
- fix: allow calls for trusted devices to fail silently [#819](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/819)

## 1.17.4 (2024-04-10)

- fix: restore support for SMS MFA [#803](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/803)

## 1.17.3 (2024-01-03)

- improve compatibility for diffeent platforms [#748](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/748)

## 1.17.2 (2023-12-22)

- fix: module not found [#748](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/748)

## 1.17.1 (2023-12-20)

- fix: main macos binary failing [#668](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/668) [#700](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/700)
- fix: debian glibc error [#741](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/741)

## 1.17.0 (2023-12-19)

- fix: macos binary failing [#668](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/668) [#700](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/700)
- fix: 'Invalid email/password combination' exception due to recent iCloud changes [#729](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/729)
- feature: `--auth-only` parameter to independently create/validate session tokens without listing/downloading photos
- feature: 2FA validation merged from `pyicloud`

## 1.16.3 (2023-12-04)

- fix: file date attribute [#714](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/714)
- fix: `icloud --username` parameter reported as not an option [#719](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/719)

## 1.16.2 (2023-09-30)

- fix: send logs to stdout [#697](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/697)

## 1.16.1 (2023-09-27)

- fix: shared libraries throw INTERNAL_ERROR for some users [#690](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/690)

## 1.16.0 (2023-09-25)

- feature: shared library support with `--list-libraries` and `--library` parameters [#455](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/455), [#489](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/489), [#678](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/678)

## 1.15.1 (2023-07-16)

- fix: excessive logging for existing and deduplicated files
- fix: add missing docker platforms back

## 1.15.0 (2023-07-16)

- fix: logs when progress bar enabled
- feature: `--dry-run` parameter to run icloudpd without changes to local files and iCloud
- fix: pypi.org license and description

## 1.14.5 (2023-07-06)

- fix: pypi publishing for macos

## 1.14.4 (2023-07-06)

- fix: docker auth during publishing

## 1.14.3 (2023-07-06)

- add binary wheel without dependencies to pypi
- fix: remove tests from pypi distributions

## 1.14.2 (2023-07-03)

- fix: finite retry on unhandled errors during photo iteration [#642](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/642)
- fix: retry on internal error during deletion [#615](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/615)

## 1.14.1 (2023-07-02)

- fix: retry authN on session error during deletion [#647](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/647)

## 1.14.0 (2023-07-01)

- fix: auto-delete date mismatch [#345](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/345)
- fix: `--version` parameter

## 1.13.4 (2023-06-14)

- experimental: fix npm packaging

## 1.13.4 (2023-06-11)

- experimental: fix npm registry publishing

## 1.13.2 (2023-06-10)

- experimental: fix npm registry publishing

## 1.13.1 (2023-06-10)

- experimental: add support for distributing `icloudpd` with [npm](README_NPM.md) package manager

## 1.13.0 (2023-04-21)

- fix: only delete files successfully downloaded [#614](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/614)

## 1.12.0 (2023-03-10)

- experimental: add macos binary [#551](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/551)
- fix: add `icloud` script to the source distribution [#594](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/594)

## 1.11.0 (2023-02-24)

- feature: add experimental mode for new cli

## 1.10.0 (2023-02-17)

- feature: add `--watch-with-interval` parameter [#568](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/568)
- fix: allow spaces in filenames [#378](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/378)
- feature: add `--notification-email-from` parameter [#496](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/496)

## 1.9.0 (2023-02-10)

- fix: replace invalid chars in filenames with '_' [#378](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/378)
- feature: add `--domain` parameter to support mainland China [#572](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/572), [#545](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/545)
- feature: add `linux/arm/v7` and `linux/arm/v6` docker image [#434](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/434)

## 1.8.1 (2023-02-03)

- fix: avoid crash when downloading over legacy `-original` name [#338](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/338)
- fix: remove mac binary unitl Apple signing is supported [#551](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/551)
- fix: PyPI distribution [#549](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/549)
- fix: keyring error [#539](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/539)

## 1.8.0 (2023-01-27)

- update dependencies to solve [#539](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/539)
- feature: a new command line option `--delete-after-download` to allow user to delete photos in the iCloud right after download is complete. [#431](https://github.com/icloud-photos-downloader/icloud_photos_downloader/pull/431), [#368](https://github.com/icloud-photos-downloader/icloud_photos_downloader/pull/368) [#314](https://github.com/icloud-photos-downloader/icloud_photos_downloader/pull/314) [#124](https://github.com/icloud-photos-downloader/icloud_photos_downloader/pull/124) [#332](https://github.com/icloud-photos-downloader/icloud_photos_downloader/pull/332)

## 1.7.3 (2023-01-20)

- deprecating python 3.6
- experimental: package `icloudpd` & `icloud` as executables [#146](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/146)

## 1.7.2 (2021-01-16)

- fix: smtp server_hostname cannot be an empty [#227](https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/227)
- fix: Warning for missing `tzinfo` in Docker image removed by adding `tzinfo`-package.
[#286](https://github.com/icloud-photos-downloader/icloud_photos_downloader/pull/286)

## 1.7.1 (2020-11-15)

- fix: dev Docker build on Windows correctly manages crlf for scripts

## 1.7.1rc1 (2020-11-10)

- fix: --only-print-filenames option displays filenames (live photos) of files that have already been downloaded #200
- fix: docker works on Windows #192

## 1.7.0 (2020-11-1)

- fix: --log-level option [#194](https://github.com/icloud-photos-downloader/icloud_photos_downloader/pull/194)
- feature: Folder structure can be set to 'none' instead of a date pattern,
so all photos will be placed directly into the download directory.
- fix: Empty directory structure being created #185
- feature: removed multi-threaded downloading and added deprecation notice to --threads-num parameter #180, #188
- fix: documentation issues, first addressed in #141 and separated contribution
info from README.md into CONTRIBUTING.md

## 1.6.2 (2020-10-23)

- Began recording updates in `CHANGELOG.md`
- fix: reduce chances of IOErrors by changing default --threads_num to 1 #155, #163
- fix: reduce chances of errors due to missing required parameters #175
- fix: missing downloading process by upgrading tqdm dependency #167

--------------------------------------------

## Earlier Versions

Please refer to the commit history in GitHub:
<https://github.com/icloud-photos-downloader/icloud_photos_downloader/commits/master>

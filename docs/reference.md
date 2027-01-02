# Reference

This page describes the command line options of `icloudpd`.

Options are of three kinds:

- **Global options** apply to the whole run and may appear anywhere on the command line:
  [`--help`](help-parameter), [`--version`](version-parameter),
  [`--use-os-locale`](use-os-locale-parameter),
  [`--only-print-filenames`](only-print-filenames-parameter),
  [`--log-level`](log-level-parameter), [`--no-progress-bar`](no-progress-bar-parameter),
  [`--threads-num`](threads-num-parameter), [`--domain`](domain-parameter),
  [`--watch-with-interval`](watch-with-interval-parameter),
  [`--password-provider`](password-provider-parameter) and
  [`--mfa-provider`](mfa-provider-parameter). Their entries below say "Global option."
- **User options** are [`--username`](username-parameter) and [`--password`](password-parameter).
  Each `--username` starts a new configuration.
- **All other options** belong to a configuration. Given after a `--username`, they apply to that
  configuration only. Given before the first `--username`, they are defaults for all
  configurations. See [Using Multiple Accounts and Config](multiple-accounts-and-configs).

When options are combined in a way that can't work, `icloudpd` prints a message and exits with
code 2 without doing anything. The rejected combinations are listed with each option.

(until-found-parameter)=
`--until-found X`
    
:   Checks assets, from most recently added to the oldest, for their local copies. 
    Downloads if not present locally. The whole process stops once X number of subsequent checks result in a local file matching the remote.

    This option is a useful optimization for incremental updates: only a small portion (X) of the existing local storage will be rechecked for existence, saving on local I/O. However, the process will not "fill the gaps" in local storage if any exist (and will not identify them).

    With several [`--album`](album-parameter) options, the count applies to each album separately.

    ```{note}
    Assets are checked by the date they were added to iCloud, not by the date they were taken/created.
    ```

(recent-parameter)=
`--recent X`
    
:   Checks X most recently added assets for their local copies. 
    Downloads if not present locally. 

    This option is mostly useful while testing and experimenting with parameters to limit the volume of downloads.

    With several [`--album`](album-parameter) options, X assets are checked in each album.

    ```{note}
    Assets are checked by the date they were added to iCloud, not by the date they were taken/created.
    ```

(album-parameter)=
`--album X`, `-a X`
    
:   Specifies which album(s) to download.

    When not specified, the whole asset collection is considered.

    ```{versionchanged} 1.31.0
    Option may be specified multiple times to download from different albums
    ```    

    An album in a folder is named by its path, as shown by
    [`--list-albums`](list-albums-parameter), e.g. `--album "Trips/2024/Italy"`.

(list-albums-parameter)=
`--list-albums`, `-l`
    
:   Lists all available albums.

    Albums in folders are listed with the folder names in front, e.g. `Trips/2024/Italy`
    for the album "Italy" in the folder "2024" in the folder "Trips". Folders themselves
    are not listed, since they hold no photos of their own.

(library-parameter)=
`--library X`
    
:   Specifies which library to use.

    Default: `PrimarySync` (the personal library). Use the name exactly as printed by [`--list-libraries`](list-libraries-parameter), e.g. `SharedSync-…` for a shared library.

    ```{note}
    Each configuration downloads from one library. To download from several, repeat `--username` with a different `--library` for each, see [Using Multiple Accounts and Config](multiple-accounts-and-configs).
    ```    

    ```{versionadded} 1.16.0
    Shared library support added for iOS 16 shared libraries
    ```

(prune-orphans-parameter)=
`--prune-orphans`

:   Moves unchanged, tracked local downloads out of the active mirror when their photos disappear from
    the selected shared library, including photos moved to a participant's
    personal library without entering Recently Deleted. Sync mode with
    `--auto-delete` requires confirmation in Recently Deleted.

    ```{versionadded} 1.33.0
    ```

    ```{versionchanged} 1.36.0
    Can be combined with [`--ignore-indexing-state`](ignore-indexing-state-parameter)
    ```

    Use `--library` to select a shared library and a dedicated `--directory` that
    is not shared with other accounts, libraries, or downloader processes.
    Overlapping destinations in the same command are rejected.

    Files are tracked only when icloudpd writes them while this option
    is enabled. The first successful run saves a baseline in `.icloudpd-prune.json`;
    it does not move anything. Later runs compare the library's current photo IDs
    with the recorded IDs and quarantine only recorded files whose content has not changed.
    Actual download paths are recorded, including deduplicated filenames, Live
    Photo videos and newly created XMP sidecars. Existing untracked files are kept
    even if their names match a current photo. Old orphans predating tracking are
    not cleaned by this option.

    Each managed file is fingerprinted with its size and SHA-256. This reads new
    downloads once more, which can be
    noticeable for large videos. Before moving a candidate, icloudpd checks
    its fingerprint again and keeps the file if its contents have changed.

    This check applies to quarantine. When exporting XMP, icloudpd can refresh
    its own sidecars even if an older version or an interrupted run left a stale
    fingerprint. Local edits that still identify icloudpd as the XMP writer
    can therefore be overwritten. For new and refreshed tracked sidecars,
    icloudpd saves the fingerprint it verified against the exported XMP.
    A later edit cannot become the baseline for quarantine during that scan.
    If a tracked XMP cannot be refreshed, icloudpd keeps its previous fingerprint
    and continues pruning other files.

    A separate, full inventory is read even when downloads are limited by
    `--recent`, `--until-found`, albums or date/type filters. Hidden photos count
    as present, and files are retained while any asset referencing the same
    original remains in the library. Empty, count-mismatched, duplicate or
    changing-count listings, cancellation and failed downloads prevent pruning
    and baseline updates. Count checks cannot detect an Apple index that is
    consistently incomplete: a matching count is not proof that a photo was removed.
    For that reason, pruning never permanently deletes files.
    `--dry-run` reports candidates without changing files or tracking state.

    Files are moved to `.icloudpd-pruned/<unique-batch>/` inside the destination,
    preserving their relative paths and never overwriting an earlier batch.
    **Exclude `.icloudpd-pruned/` and its contents from external photo-library or
    gallery scans**; do not assume every scanner ignores hidden directories.
    There is no automatic restoration or purge, and quarantine does not reclaim disk space.
    Periodically check its disk usage (for example, `du -sh .icloudpd-pruned` on
    POSIX systems) and review old batches before manually removing them.
    To restore a file, stop the downloader and move it from its batch back to the
    same relative path under the destination, without overwriting a newer file.
    If a photo reappears in iCloud, normal downloading may create another active
    copy; the quarantined copy is still retained. Review batches before removing them manually.

    The snapshot is bound to the account, library, time zone and output settings,
    not download limits or filters such as `--recent` and `--until-found`.
    Context mismatches, busy or unsupported locks, inventory errors and tracking
    failures warn and skip pruning without failing or stopping the download run.
    They do not migrate or advance the baseline. Use a new dedicated directory
    for a different output configuration. Removing the snapshot explicitly
    resets tracking; previously downloaded files then become untracked and are kept.
    Do not edit the snapshot or run other
    downloaders against its destination.

    The option is rejected (exit code 2) without a shared library selected with `--library`
    (the default `PrimarySync` is not accepted), when combined with `--delete-after-download`,
    `--keep-icloud-recent-days` or `--only-print-filenames`, and when its `--directory`
    is inside, or contains, the `--directory` of another configuration in the same command.
    When combined with [`--ignore-indexing-state`](ignore-indexing-state-parameter), pruning
    still runs when iCloud's indexing check failed on a missing `CPLContainerRelation` index,
    and is skipped with a warning for that run when iCloud kept reporting `RUNNING`.
    An empty shared library is deliberately not pruned; remove its local files manually if intended.

    An OS lock on `.icloudpd-prune.lock` prevents overlapping pruning runs
    (`flock` on POSIX, byte-range locking on Windows). The OS releases it when
    the process exits, including after a crash; the lock file intentionally remains
    and does not need removing. Never delete it while another run might hold it.
    A filesystem that cannot provide the lock only disables pruning, not downloads.
    The snapshot is atomically replaced after a successful pruning run.
    Interrupted or failed runs can leave new files untracked or some files already
    quarantined, but no bytes are permanently deleted. Those untracked files are
    preserved rather than guessed to be safe to move.

(prune-orphans-adopt-existing-parameter)=
`--prune-orphans-adopt-existing`

:   Explicitly adopts an existing dedicated shared-library mirror on the first
    successful `--prune-orphans` run. Unlike normal tracking, this also handles
    old orphans that disappeared from iCloud before tracking was enabled.

    ```{versionadded} 1.33.0
    ```

    **This declares that all recognized photo/video files and associated
    `.<media-extension>.xmp` sidecars directly in `--directory` belong exclusively
    to the selected shared-library mirror.** Ownership cannot be inferred from
    filenames. Do not use it on a directory containing personal files, multiple
    libraries or files from other size/naming settings. Existing local edits are
    taken as the adoption baseline; they cannot be identified retroactively.

    Bootstrap is deliberately limited to `--folder-structure none`, original
    photo and Live Photo video sizes, Live Photos enabled, `--align-raw as-is`,
    `--file-match-policy name-size-dedup-with-suffix` and
    `--live-photo-mov-filename-policy suffix`. Keep the same filename-cleaning and
    output settings that produced the existing mirror. Other layouts are not migrated.

    The option is rejected (exit code 2) without `--prune-orphans`, and when any of these
    settings differ: `--folder-structure` other than `none`, a `--size` other than `original`,
    `--live-photo-size` other than `original`, `--skip-live-photos`, or another
    `--align-raw`, `--file-match-policy` or `--live-photo-mov-filename-policy`.

    A validated full inventory, including Hidden, is matched using the downloader's
    filename selection in an inspection-only mode, without fetching media or
    writing metadata. Matching is **name-first, not size-first**: current canonical
    names, known legacy `-original` names and current size-suffixed collision names
    are retained even if EXIF rewriting or another tool changed their size.
    Live Photo videos and associated sidecars use the same protection. Only media
    whose name matches no current photo is quarantined in the bootstrap run.

    Ambiguous matches are deliberately retained: if multiple current photos share
    a filename, the base file is kept while any of them remains. This can preserve
    an old orphan with a colliding name rather than risk moving a current file.
    Adoption does not change the normal downloader's size-based deduplication or
    fix its existing EXIF-related duplicate-download behavior.

    Matching existing files are fingerprinted with their current size/SHA-256 and
    enrolled for future tracked pruning. This reads each adopted file, including
    large videos, once more. Non-media files, temporary files and subdirectories
    (including NAS metadata and previous quarantine batches) are left alone.
    Unsafe or symlinked candidates stop bootstrap with a warning rather than
    following them. Quarantine and restoration work as described above.

    Preview using your existing command and unchanged settings, for example:

    ```sh
    icloudpd --username user@icloud.com --library 'SharedSync-YOUR-LIBRARY-ID' \
      --directory ./shared-library --folder-structure none --size original \
      --prune-orphans --prune-orphans-adopt-existing --dry-run
    ```

    Back up the mirror and review every candidate before repeating without
    `--dry-run`. Once a baseline exists, this option does not rescan or adopt
    additional untracked media, even in watch mode. Remove it after successful
    adoption and keep `--prune-orphans` for ordinary runs. If the snapshot is later
    removed while the bootstrap flag remains enabled, adoption will run again.

(list-libraries-parameter)=
`--list-libraries`
    
:   Lists all libraries available for the account.

    ```{versionadded} 1.16.0
    Shared library support added for iOS 16 shared libraries
    ``` 

(ignore-indexing-state-parameter)=
`--ignore-indexing-state`
    
:   Continues when iCloud keeps reporting the selected library as still indexing. Only the library
    that is used is checked (`--list-libraries` skips the check). Without this option, icloudpd
    checks the indexing state up to 15 times, about 4 seconds apart, and stops with
    "Apple iCloud Photo Library (<zone>) has not finished indexing yet" if iCloud never answers that
    indexing has finished. iCloud can keep giving that answer for hours for a library that lists
    normally. A check that iCloud answers with `ATOMIC_ERROR` instead of a state uses up one of
    those attempts, with or without this option; if every check ends that way, the run stops with
    that error.

    With this option, icloudpd continues after the last check if every answer said the library is
    still indexing, and logs a warning that the listing may be incomplete. The message at the end
    of the run says so too, instead of "All photos and videos have been downloaded". Any other
    answer, such as another error or state, still stops the run, with one exception below.

    While iCloud reports this state, the listing may really be incomplete, so some assets may not
    be downloaded. A later run without the option, once iCloud reports that indexing has finished,
    picks up what is missing.

    On some accounts iCloud's indexing check answers FAILED, alone or between RUNNING answers,
    with an error that consists only of `CKCloudDBException:No index with requested name:
    CPLContainerRelation…` (one or more, joined with `, `). The check then never finishes, but
    the listing doesn't use that index, so the library lists completely. With this option such
    answers are accepted too. Because a run without the option never gets past this check, the
    message at the end of the run says that the option is needed on every run for that library,
    instead of suggesting a run without it. That message is logged at INFO level, because it's
    the expected state for such accounts (the warning at the start already says the check is
    bypassed). A FAILED answer with any other error still stops the
    run.

    Can't be combined with [`--auto-delete`](auto-delete-parameter),
    [`--delete-after-download`](delete-after-download-parameter) or
    [`--keep-icloud-recent-days`](keep-icloud-recent-days-parameter) (exit code 2), so that an
    incomplete listing can never lead to deletions. Can be combined with
    [`--prune-orphans`](prune-orphans-parameter): pruning still runs when iCloud's check failed
    on a missing `CPLContainerRelation` index, and is skipped with a warning when iCloud kept
    reporting `RUNNING`.

    ```{versionadded} 1.34.0
    ```

    ```{versionchanged} 1.36.0
    Can be combined with [`--prune-orphans`](prune-orphans-parameter)
    ```

(watch-with-interval-parameter)=
`--watch-with-interval X`
    
:   Runs `icloudpd` forever, periodically re-checking iCloud for changes ("watch"). The interval is specified in seconds, e.g. 3600 will be a 1-hour interval.

    Global option.

    Too short an interval may trigger throttling on Apple's side, although no evidence has been reported.

    Can't be combined with [`--list-albums`](list-albums-parameter),
    [`--list-libraries`](list-libraries-parameter),
    [`--only-print-filenames`](only-print-filenames-parameter) or
    [`--auth-only`](auth-only-parameter) (exit code 2).

    ```{versionadded} 1.10.0
    ```

(version-parameter)=
`--version`
    
:   Reports the current version and commit hash & date that the version was built from, and exits.

    Global option. Can't be combined with [`--help`](help-parameter).

    ```{note}
    If `--use-os-locale` is also specified, then the date is formatted according to the OS locale.
    ```    

(use-os-locale-parameter)=
`--use-os-locale`
    
:   Instructs `icloudpd` to use the OS locale. If not specified (and by default), US English is used.

    Global option.

    ```{versionadded} 1.22.0
    ```

    ```{seealso}
    The [File Naming](naming) section discusses the affected behavior
    ```    

(dry-run-parameter)=
`--dry-run`
    
:   If specified, no changes to local storage or iCloud remote storage are made.

    Authentication will be performed and remote files will be checked against local storage. Any differences will be reported instead of performing downloads.

    This parameter is useful for experimenting with new parameters.

    ```{versionadded} 1.15.0
    ```

(domain-parameter)=
`--domain X`
    
:   Access to Apple servers is blocked from mainland China. As an alternative, the iCloud service is available on an internal `.cn` domain, which can be specified for `icloudpd` to work from mainland China.

    Global option. Default is `com`. `cn` is the only other option available (`--domain cn`).

    ```{versionadded} 1.9.0
    ```

(password-parameter)=
`--password X`, `-p X`
    
:   Specifies the iCloud password to use for authentication. User option: it applies to the
    configuration started by the `--username` before it. It is used only when
    [`--password-provider`](password-provider-parameter) includes `parameter` (the default does).

    ```{note}
    Supplying credentials through command line parameters is not considered a good practice since they can be logged and/or otherwise exposed. Consider using other [password providers](password-providers).
    ``` 

(directory-parameter)=
`--directory X`, `-d X`
    
:   Specifies the root folder where the [folder structure](folder-structure-parameter) will start and files will be downloaded.

    Required for each configuration, unless [`--auth-only`](auth-only-parameter),
    [`--list-albums`](list-albums-parameter) or [`--list-libraries`](list-libraries-parameter)
    is given. Without it, `icloudpd` exits with code 2.

(live-photo-directory-parameter)=
`--live-photo-directory X`

:   Downloads the video part of Live Photos to directory X instead of next to the photo.
    The [folder structure](folder-structure-parameter) is applied inside it in the same way
    as in [`--directory`](directory-parameter), so with the default structure the video of
    a Live Photo taken on 4 November 2020 goes to `X/2020/11/04/`.
    [`--auto-delete`](auto-delete-parameter) tracks those videos there.
    Changing this destination disables cleanup until you stop icloudpd and move
    `.icloudpd-autodelete.json` aside in the main download directory.
    Videos downloaded before the option was set stay next to the photos: they are not moved,
    and `--auto-delete` doesn't remove them.

    Can't be combined with [`--skip-live-photos`](skip-live-photos-parameter) or
    [`--prune-orphans`](prune-orphans-parameter).

    ```{versionadded} 1.34.0
    ```

(screenshot-directory-parameter)=
`--screenshot-directory X`

:   Downloads screenshots to directory X instead of [`--directory`](directory-parameter).
    The [folder structure](folder-structure-parameter) is applied inside it in the same way
    as in [`--directory`](directory-parameter).
    [`--auto-delete`](auto-delete-parameter) tracks screenshots there.
    Changing this destination disables cleanup until you stop icloudpd and move
    `.icloudpd-autodelete.json` aside in the main download directory.
    Screenshots downloaded before the option was set stay in [`--directory`](directory-parameter):
    they are not moved, and `--auto-delete` doesn't remove them. Setting this on an existing library
    causes all screenshots to be re-downloaded into X.

    Screen recordings are videos, not screenshots, so they go to [`--directory`](directory-parameter)
    (or [`--video-directory`](video-directory-parameter)). If an asset is ever marked as both a
    screenshot and a video, `--screenshot-directory` takes precedence.

    Can't be combined with [`--skip-screenshots`](skip-screenshots-parameter) or
    [`--prune-orphans`](prune-orphans-parameter).

    ```{versionadded} 1.35.0
    ```

(video-directory-parameter)=
`--video-directory X`

:   Downloads standalone videos to directory X instead of [`--directory`](directory-parameter).
    The [folder structure](folder-structure-parameter) is applied inside it in the same way
    as in [`--directory`](directory-parameter).
    [`--auto-delete`](auto-delete-parameter) tracks videos there.
    Changing this destination disables cleanup until you stop icloudpd and move
    `.icloudpd-autodelete.json` aside in the main download directory.
    Videos downloaded before the option was set stay in [`--directory`](directory-parameter):
    they are not moved, and `--auto-delete` doesn't remove them. Setting this on an existing library
    causes all videos to be re-downloaded into X.

    The video part of a Live Photo does not go to `--video-directory`: it stays next to the
    photo in [`--directory`](directory-parameter) or goes to [`--live-photo-directory`](live-photo-directory-parameter).
    Screen recordings are videos, so they go here. If an asset is ever marked as both a
    screenshot and a video, `--screenshot-directory` takes precedence.

    Can't be combined with [`--skip-videos`](skip-videos-parameter) or
    [`--prune-orphans`](prune-orphans-parameter).

    ```{versionadded} 1.35.0
    ```

(file-match-policy-parameter)=
`--file-match-policy X`
    
:   Specifies an algorithm (policy) to match remote files to local files: `name-size-dedup-with-suffix` (default) or `name-id7`.

    ```{versionadded} 1.20.0
    ```

    ```{seealso}
    Discussion of [File Naming and Deduplication](naming)
    ``` 

(temp-suffix-parameter)=
`--temp-suffix`
    
:   Suffix of the temporary files that are used while a download is in progress, and while [`--prune-orphans`](prune-orphans-parameter) saves its snapshot. Default is `.part`. Change it if the destination refuses files with this suffix, for example a WebDAV mount of Nextcloud. The suffix must start with a dot, and suffixes that end with a media or `.xmp` extension are rejected, so a leftover temporary file is never mistaken for a photo. Files left by an interrupted download are only resumed when the same suffix is used again.

    ```{versionadded} 1.34.0
    ```

(username-parameter)=
`--username X`, `-u X`
    
:   Specifies the Apple ID (email address) used for authenticating to iCloud. The value is
    converted to lower case.

    Required: without a `--username`, `icloudpd` downloads nothing.

    Each `--username` starts a new configuration. Options after it, up to the next `--username`,
    apply to that configuration only. May be used multiple times to introduce different
    configurations and/or accounts. See [Using Multiple Accounts and Config](multiple-accounts-and-configs).

    ```{versionchanged} 1.32.0
    Option may be specified multiple times
    ```

(adp-web-access-parameter)=
`--adp-web-access`
    
:   Requests iCloud web access consent after authentication, which is required for accounts with Advanced Data Protection (ADP). Needs `Access iCloud Data on the Web` enabled on the account. You approve a notification on an Apple device, and again when Apple ends the approval, which can be before the next run. See [ADP](adp).

    ```{versionadded} 1.33.0
    ```

(auth-only-parameter)=
`--auth-only`
    
:   Performs authentication, persists authentication results (tokens/cookies), and exits without processing assets.

    ```{versionadded} 1.17.0
    ```

(cookie-directory-parameter)=
`--cookie-directory X`
    
:   Customizes the folder used for persisting authentication results (cookies/tokens). If not specified, `~/.pyicloud` is used.

(size-parameter)=
`--size X`
    
:   Customizes the size of the asset to download: `original` (default), `medium`, `thumb`,
    `adjusted` or `alternative`. May be specified multiple times to download several sizes.

    ```{versionchanged} 1.19.0
    Option may be specified multiple times. `adjusted` and `alternative` added
    ```

    ```{seealso}
    Details on [Asset sizes](size)
    ```

(force-size-parameter)=
`--force-size`
    
:   If specified, only the requested size will be downloaded. Otherwise, the `original` size will be downloaded instead of the missing size.

    ```{seealso}
    [`--size` parameter](size-parameter)
    ```

(live-photo-size-parameter)=
`--live-photo-size X`
    
:   Customizes the size of the video part of Live Photos to download: `original` (default),
    `adjusted`, `medium` or `thumb`.

    `adjusted` downloads the edited video of an edited Live Photo (the medium one) and the `original`
    video of an unedited one. See [Live Photo Videos](size).

    ```{versionchanged} 1.36.0
    `adjusted` added
    ```

    ```{versionchanged} 1.33.0
    `thumb` works; before, it stopped `icloudpd` at startup
    ```

(skip-videos-parameter)=
`--skip-videos`
    
:   If specified, video assets will not be processed.

    Can't be combined with [`--skip-photos`](skip-photos-parameter) in the same configuration (exit code 2).

(exclude-filename-parameter)=
`--exclude-filename`
    
:   Assets whose filename matches the pattern are not processed, for example `--exclude-filename "IMG_12*.JPG"`. The pattern can use `*`, `?` and `[...]` and is matched without regard to case, so `[a-z]` also matches upper case letters.

    The pattern is matched against the asset's filename, with [`--file-match-policy`](file-match-policy-parameter) applied, and a match skips the whole asset, including its Live Photo video and RAW file. Files icloudpd derives from the asset aren't matched on their own: `*.MOV` doesn't skip the video of a Live Photo, size suffixes like `-medium` are never matched, and with `name-id7` the pattern has to allow for the id, e.g. `IMG_1234*.JPG`.

    The option can be repeated. Patterns given before the first `--username` apply to every user and are combined with the user's own patterns. Like other filters, it leaves the excluded assets alone when deleting from iCloud.

    ```{versionadded} 1.34.0
    ```

(skip-photos-parameter)=
`--skip-photos`
    
:   If specified, photo assets will not be processed.

    Can't be combined with [`--skip-videos`](skip-videos-parameter) in the same configuration (exit code 2).

    ```{versionadded} 1.30.0
    ```

(delete-list-parameter)=
`--delete-list FILE`

:   Delete from iCloud the assets listed in `FILE`, and download nothing. Every line is `FILENAME<TAB>SIZE<TAB>DATE`, with `SIZE` the size in bytes of the original in iCloud and `DATE` the creation date of the asset, either a unix timestamp in seconds or an ISO 8601 date and time **with a UTC offset or `Z`** (for example `2024-01-31T14:05:09+01:00`). A date without an offset, a value such as `20240101`, and dates before 2001 or after 2100 are rejected, because they would be read in a time zone that depends on the machine or are no photo dates. Lines starting with `#` are ignored.

    An asset matches when its original file name and size are equal and its own date is within two minutes of the `DATE`. The name may also carry the id suffix of [`--file-match-policy name-id7`](file-match-policy-parameter) (accepted whether or not that option is used), or the size suffix that [`--file-match-policy name-size-dedup-with-suffix`](file-match-policy-parameter) gives a second photo with the same name (`IMG_0001-123456.JPG`), when that suffix is the asset's own size. Every line is kept, so two photos that share name and size can be told apart by their dates. A line that asks for a photo another line already asked for is reported and the photo is deleted once.

    A line can also name a local file instead: `path:FILE`, with `FILE` relative to [`--directory`](directory-parameter) (an absolute path inside it works too). Such a line is looked up in the record that [`--auto-delete`](auto-delete-parameter) keeps in that folder, which says which iCloud asset each downloaded file belongs to, so name, size and date don't matter and a file renamed by `name-size-dedup-with-suffix` or changed by [`--set-exif-datetime`](set-exif-datetime-parameter) is found too. The line is reported as not found, and nothing is deleted for it, when the folder has no such record, when the file isn't in it (downloaded without `--auto-delete`, or moved or renamed since), when the file is missing, or when its contents changed since the record noted it (which is not always the moment of the download). It never falls back to name, size and date. The record is only used with the same account, library and download options (`--size`, `--folder-structure`, `--file-match-policy`, `--set-exif-datetime` and so on) as the runs that wrote it; otherwise every `path:` line is reported as not found. The asset is found by its date in iCloud, with one request per line, or by reading the whole library if it is not listed near that date. `path:` lines need `--directory`, and can be mixed with the other lines.

    `icloudpd` knows where to look: it reads the newest 100 assets first and then searches by date, so even a large library is checked within seconds. The search assumes that iCloud lists the library newest first by capture date, which is not guaranteed; an entry that is not found there is therefore looked for in the whole library (once for all such entries, with a warning in the log) before it is reported as not found, which can take minutes for a large library. The same happens for an entry that matches only through a size suffix (`IMG_0001-123456.JPG`), to rule out another asset really named like that elsewhere in the library.

    Everything is checked before `icloudpd` signs in: a missing or malformed file, a list longer than [`--delete-list-max`](delete-list-max-parameter), and options that would be ignored (`--album`, `--recent`, `--until-found`, `--skip-videos`, `--skip-photos`, `--skip-live-photos`, `--skip-created-before`, `--skip-created-after`, `--skip-screenshots`, `--exclude-filename`, `--live-photo-directory`, `--screenshot-directory`, `--video-directory`, `--xmp-sidecar-only`, `--ignore-indexing-state`, `--prune-orphans`, `--auto-delete`, `--delete-after-download`, `--keep-icloud-recent-days`, `--only-print-filenames`, `--auth-only`) end with exit code 2. `--delete-list` cannot be combined with `--watch-with-interval`, because the list would run again every interval. `--directory` is only needed for `path:` lines.

    The exit code is 0 only when every line was dealt with. Entries that are not found, are ambiguous (several assets match) or that iCloud refuses to delete (it asks to try again later, or the request fails) end with exit code 1; a failing entry does not stop the others. The last log line is a summary, for example `Delete list summary: deleted=3 not_found=1 failed=0 ambiguous=0` (`would_delete=` with `--dry-run`).

    Be aware of what one line deletes:

    - It deletes the whole asset. The video of a Live Photo goes with it, and the JPG line of a RAW+JPEG pair deletes both.
    - Lines for the `.MOV` of a Live Photo, for the RAW file of a pair or for an edited version never match, because the size is that of the original.
    - In a shared library the deletion applies to every participant.
    - A downloaded file is not always the same size as the original in iCloud: [`--set-exif-datetime`](set-exif-datetime-parameter) writes a date into photos that have none, which makes the file a little larger. A line with the size of such a file does not match; take `SIZE` from iCloud, or from the file before `icloudpd` changed it.

    Deleted assets go to *Recently Deleted* in iCloud and can be restored there for about 30 days. Combine with [`--dry-run`](dry-run-parameter) to see what would be deleted. With `--dry-run`, a line for a JPEG that is not found but is up to 1 KiB larger than a photo with its name and date also names that photo and its size in iCloud. It may be the same photo, which [`--set-exif-datetime`](set-exif-datetime-parameter) made larger when it was downloaded, or a different one: changing `SIZE` in the line to that number deletes that photo, so open it in iCloud and compare it with your file first. It is never deleted. Only lines with a `DATE` get this hint, and when several photos fit, it says so instead of naming one.

    ```{versionadded} 1.35.0
    ```

(delete-list-allow-undated-parameter)=
`--delete-list-allow-undated`

:   Accept lines without a `DATE` in the file given with [`--delete-list`](delete-list-parameter). Such a line matches by file name and size alone and needs the whole library to be read. Once the photo it means is gone (deleted earlier, on a device or by a previous run), another photo with the same name and size would match and be deleted, so use this only for a list you have just made and have checked with `--dry-run`.

    ```{versionadded} 1.35.0
    ```

(delete-list-max-parameter)=
`--delete-list-max N`

:   Refuse to run if the file given with `--delete-list` has more than `N` entries. Default: 50.

    ```{versionadded} 1.35.0
    ```

(skip-screenshots-parameter)=
`--skip-screenshots`
    
:   Leaves out photos that iCloud marks as screenshots, the ones in the Screenshots album of Photos. Screen recordings are videos and are not left out.

    ```{versionadded} 1.34.0
    ```

(skip-live-photos-parameter)=
`--skip-live-photos`
    
:   If specified, the video part of Live Photos is not downloaded. The still image is still downloaded.

    When combined with [`--delete-after-download`](delete-after-download-parameter) or [`--keep-icloud-recent-days`](keep-icloud-recent-days-parameter), Live Photos are not deleted from iCloud, since their video is not downloaded; a warning at startup says so.

(auto-delete-parameter)=
`--auto-delete`

:   If specified, unchanged tracked files for assets deleted in iCloud (actually moved
    to the Recently Deleted album) can also be deleted locally. Auto-delete requires complete, unfiltered
    active-library scans. A local file becomes eligible only after its stable iCloud
    asset ID is absent from two consecutive complete scans and is present in Recently
    Deleted. The first run only initializes the safety manifest.

    ```{warning}
    Local files are deleted permanently; they are not moved to a trash folder. Run
    with `--dry-run` first: the lines with "Would delete" show what the next run
    deletes. Before 1.37.0, auto-delete was skipped on every run for accounts where
    iCloud counts more items in Recently Deleted than it lists. It now runs there
    too, so it can start deleting files after an upgrade.
    ```

    With `--recent`, `--until-found`, `--album`, `--skip-created-before`,
    `--skip-created-after`, `--skip-photos`, `--skip-videos`, `--skip-screenshots`
    or `--exclude-filename`, downloads continue with a warning and auto-delete is
    skipped. Filtered, print-only, cancelled, empty or incomplete scans do not
    advance the manifest's complete-scan history or delete files. An asset whose
    download fails or whose requested size is unavailable still counts as active
    when iCloud lists it. A fresh inventory includes hidden photos and retains
    originals still referenced by another asset.

    Tracking is stored in `.icloudpd-autodelete.json` in the download directory,
    alongside the independent `.icloudpd-prune.json` snapshot. Both use the same
    `scope` (account, domain, library, time zone and output settings) and `files`
    format: asset ID → path → size and SHA-256. Paths under the main destination
    are relative. Sync can also track files in explicitly configured external
    Live Photo, screenshot or video directories. The auto-delete manifest
    stores complete-scan history for the two-scan rule.
    The manifests remain separate because auto-delete requires Recently Deleted,
    whereas orphan pruning handles assets disappearing from a shared library.

    Use a dedicated destination for each account, library and output configuration.
    A mismatched or unreadable manifest warns and disables auto-delete while
    downloads continue. To start over after a scope change, stop icloudpd and
    move `.icloudpd-autodelete.json` out of the download directory. The next complete
    run only builds a new baseline. The manifest is replaced atomically.
    In a multi-user command with auto-delete, sharing or nesting any primary or
    alternate destination across configurations exits with code 2 before sign-in.
    For directories that do not yet exist, use distinct names even on filesystems
    where names can differ only by case.
    Separate commands must also use disjoint trees because ownership is local to
    each manifest. If another run holds a destination lock, icloudpd exits with
    code 1 before downloading for that configuration. `--dry-run` leaves the
    manifest and tracked files unchanged.

    SHA-256 is calculated when a file is first tracked, including already present
    files matched to current assets, and again before deletion. This adds a full-file
    read at those points, especially noticeable for large videos or the initial scan.
    A successful icloudpd rewrite of an unchanged tracked XMP sidecar refreshes
    its fingerprint. An externally modified tracked sidecar keeps its old
    fingerprint and is left alone. After an interruption, icloudpd uses
    `.icloudpd-autodelete-xmp.jsonl` to verify its own writes against the last
    saved manifest. This recovery does not count as a scan. When auto-delete
    cannot load a manifest (filtered run, unreadable state or scope mismatch),
    icloudpd can create new sidecars and leaves existing sidecars untouched.
    If any tracked member changed, is unexpectedly missing or has an unsafe path,
    its remaining files are kept.
    Unfinished deletions are reconciled on the next complete run, still subject
    to the two-scan and Recently Deleted checks.
    Ownership checks also compare filesystem identities, so case variants,
    equivalent Unicode names and hard links to a file owned by another asset
    preserve the whole asset. Entries whose files are all gone are removed from
    the manifest. Other stale entries expire after 30 consecutive complete scans
    of absence. Expiry only removes tracking records and preserves sharing
    protections on remaining entries.

    Can't be combined with [`--keep-icloud-recent-days`](keep-icloud-recent-days-parameter) or
    [`--delete-after-download`](delete-after-download-parameter) (exit code 2): the assets they
    move to Recently Deleted would then be deleted locally as well. Can't be combined with
    [`--ignore-indexing-state`](ignore-indexing-state-parameter) either (exit code 2).

    ```{seealso}
    [Modes of operation](mode)
    ```

(delete-after-download-parameter)=
`--delete-after-download`
    
:   If specified, assets downloaded locally will be deleted in iCloud (actually moved to the Recently Deleted album). Deprecated, use [`--keep-icloud-recent-days`](keep-icloud-recent-days-parameter) instead.

    Can't be combined with [`--auto-delete`](auto-delete-parameter),
    [`--keep-icloud-recent-days`](keep-icloud-recent-days-parameter),
    [`--prune-orphans`](prune-orphans-parameter) or
    [`--ignore-indexing-state`](ignore-indexing-state-parameter) (exit code 2).

    ```{note}
    If remote assets were not downloaded, e.g., because they were already in local storage, they will NOT be deleted in iCloud. With [`--skip-live-photos`](skip-live-photos-parameter), Live Photos are also not deleted from iCloud, since their video is not downloaded; a warning at startup says so.
    ```

    ```{versionadded} 1.8.0
    ```

    ```{deprecated} 1.26.0
    ```

(keep-icloud-recent-days-parameter)=
`--keep-icloud-recent-days X`
    
:   Deletes assets in iCloud after they were downloaded or confirmed to be present locally, except for the ones taken within the specified number of days. If set to 0, all photos will be deleted from iCloud.

    If any filters are used, e.g., [`--skip-videos`](skip-videos-parameter), then assets excluded from processing by filters are not subject to deletion from iCloud. For example, running icloudpd with [`--skip-videos`](skip-videos-parameter) on a huge iCloud collection of videos will download and delete nothing.

    The timestamp when the asset was taken (aka "created date") as reported by iCloud is used for calculating the age of the asset. For example, an asset taken in 2000, but added to iCloud in 2024, will be 25 years old in 2025. The same timestamp is used for the folder structure in the current system.

    Assets for which iCloud reports no creation date are not deleted, because their age is unknown. icloudpd logs a warning for each of them.

    If the parameter is not specified, then nothing is deleted from iCloud.

    Can't be combined with [`--auto-delete`](auto-delete-parameter), which would delete the local copies of the assets this moves to Recently Deleted, or with [`--delete-after-download`](delete-after-download-parameter), [`--prune-orphans`](prune-orphans-parameter) or [`--ignore-indexing-state`](ignore-indexing-state-parameter) (exit code 2).

    Only assets that the run looks at are considered for deletion. With [`--recent`](recent-parameter), assets beyond the first X are not checked, and with [`--until-found`](until-found-parameter), assets after the point where the run stops are not checked, so they stay in iCloud. icloudpd logs a warning at startup when these are combined.

    ```{versionadded} 1.26.0
    ```

    ```{seealso}
    [Modes of operation](mode)

    [Folder Structure](folder-structure)
    ```

(only-print-filenames-parameter)=
`--only-print-filenames`
    
:   If specified, no downloading will occur, but only file paths will be printed in the output (no other info goes into the output either). Nothing is deleted, locally or in iCloud.
    If the run fails, the last errors are written to the standard error output (stderr) and the exit code is 1.

    Global option. Can't be combined with [`--watch-with-interval`](watch-with-interval-parameter)
    or [`--prune-orphans`](prune-orphans-parameter) (exit code 2).

    ```{seealso}
    [`--dry-run` parameter](dry-run-parameter)
    ```

(folder-structure-parameter)=
`--folder-structure X`
    
:   Specifies the subfolder naming scheme, applied to the creation date of each asset.
    Default: `{:%Y/%m/%d}`. Use `none` to put all files directly into
    [`--directory`](directory-parameter). A format that can't be applied to a date is rejected
    at startup.

    ```{seealso}
    Details in the [Folder structure](folder-structure) section.
    ```

(set-exif-datetime-parameter)=
`--set-exif-datetime`
    
:   If specified, the date/time the asset was taken/created is written into the EXIF tags
    `DateTime`, `DateTimeOriginal` and `DateTimeDigitized` of newly downloaded JPEG files that have
    no `DateTimeOriginal` tag yet. Other files are not changed.

(no-progress-bar-parameter)=
`--no-progress-bar`
    
:   If specified, the progress bar is suppressed. This is valuable when streaming output to a file.
    The progress bar is also suppressed when no terminal is attached.

    Global option.

(log-level-parameter)=
`--log-level X`

:   Sets the level of log messages: `debug` (default), `info` or `error`.

    Global option. Ignored with [`--only-print-filenames`](only-print-filenames-parameter),
    which turns off all log messages.

(keep-unicode-in-filenames-parameter)=
`--keep-unicode-in-filenames`
    
:   If specified, Unicode characters will be preserved in filenames. Otherwise they are removed (default).

    ```{versionadded} 1.18.0
    ```

(live-photo-mov-filename-policy-parameter)=
`--live-photo-mov-filename-policy X`
    
:   Customizes the naming of the video portion of live photos: `suffix` (default) adds `_HEVC`
    to the name, `original` keeps the name as is.

    ```{versionadded} 1.18.0
    ```

    ```{seealso}
    Details in the [Live Photo](naming) section.
    ```

(align-raw-parameter)=
`--align-raw X`
    
:   Customizes the treatment of RAW+JPEG assets: `as-is` (default), `original` or `alternative`.

    ```{versionadded} 1.19.0
    ```

    ```{seealso}
    Details in the [RAW+JPEG](raw) section.
    ```

(password-provider-parameter)=
`--password-provider X`
    
:   Customizes the intake of the password for iCloud authentication: `parameter`, `keyring`,
    `console` or `webui`. May be specified multiple times; providers are tried in the given order.
    Default: `parameter`, `keyring`, `console`.

    Global option.

    ```{versionadded} 1.20.0
    ```

    ```{versionchanged} 1.21.0
    `webui` added
    ```

    ```{seealso}
    Details in the [Password providers](password-providers) section.
    ```

(mfa-provider-parameter)=
`--mfa-provider X`
    
:   Customizes the intake of the multi-factor authentication (MFA) code for iCloud authentication:
    `console` (default) or `webui`.

    Global option.

    ```{versionadded} 1.21.0
    ```

    ```{seealso}
    Details in the [MFA providers](authentication) section.
    ```

(login-confirmation-parameter)=
`--login-confirmation X`

:   Asks for confirmation in the Web UI before signing in to iCloud when the session is missing or expired, so that Apple's sign-in request only arrives when expected.

    ```{versionadded} 1.38.0
    ```

    ```{seealso}
    Details in the [Login Confirmation](login-confirmation) section.
    ```

(mfa-no-auto-push-parameter)=
`--mfa-no-auto-push`

:   With `--mfa-provider console`, do not send the sign-in prompt to your Apple devices before asking
    for the code. By default `icloudpd` triggers that prompt first, so every trusted device shows
    "Allow sign in?" even when you then choose to get the code by SMS. Use this option when the
    code is meant to come by SMS only, for example for a family member's device that should not
    be prompted. With the option on, pick a phone number at the prompt to get a text message, or
    get a code on a device (Settings > your name > Sign-In & Security > Get Verification Code);
    no code arrives on its own. An account with no trusted phone number still gets the prompt,
    since there is no SMS to choose.

    Can't be combined with `--mfa-provider webui` (which always sends the prompt and has no SMS
    choice yet); `icloudpd` then exits with code 2. Global option: it applies to every Apple ID
    in the command, and only to `icloudpd`, not the `icloud` tool.

    ```{versionadded} 1.36.0
    ```

(webui-host-parameter)=
`--webui-host X`

:   Address the [web UI](webui) server listens on. Default: `0.0.0.0` (all network interfaces). Use `127.0.0.1` to allow access from this computer only; the web UI is not password protected.

    ```{versionadded} 1.34.0
    ```

(webui-url-parameter)=
`--webui-url X`

:   Address where you open the [web UI](webui), for example `http://nas.local:8080`. The
    [notification email](smtp-parameter) includes it as a link when the password or code is
    entered in the web UI, or when it asks you to press *Start* there. Default: no link. It
    doesn't change where the web server listens; see
    [Link in the Notification Email](webui-notification-link). Global option.

    ```{versionadded} 1.37.0
    ```

(webui-api-parameter)=
`--webui-api`

:   Serves a read-only status API from the [web UI](webui) server, so that other programs can follow what `icloudpd` does. Off by default. The API is only available while the web UI server runs, which needs `webui` as [MFA provider and/or Password Provider](authentication). Without it, `icloudpd` logs a warning and the option does nothing.

    ```{seealso}
    The endpoints are described in the [Status API](webui-status-api) section of the web UI page, and the exposure in [Security](webui-security).
    ```

    ```{versionadded} 1.35.0
    ```

(xmp-sidecar-parameter)=
`--xmp-sidecar`

:   Exports additional data as XMP sidecar files (default: don't export).

    icloudpd writes or refreshes each sidecar as it processes the item, including
    on filtered runs. By default it updates its own XMPs in place through hard
    links and symbolic links, so the change is visible through every link to
    the file. It leaves sidecars created by other tools alone. If icloudpd
    cannot read, render or write an XMP, it logs a warning and continues with
    the other items. The same rules apply to
    [`--xmp-sidecar-only`](xmp-sidecar-only-parameter).

    With [`--auto-delete`](auto-delete-parameter), icloudpd preserves a tracked
    hard-linked XMP when its metadata changes. If another original takes over
    the same path, fingerprints from owners active in the last complete scan
    take precedence over older claims. If the applicable fingerprints disagree,
    icloudpd warns, leaves the XMP alone and protects the new owner from local
    deletion. Otherwise, once the extra links are gone, icloudpd can refresh
    the XMP if it still matches the saved fingerprint. These checks apply to
    the same path. Writing through a different path to the same file can still
    modify all its hard links.

    If icloudpd cannot parse an XMP during export, `--auto-delete` does
    not use it as a new baseline for deletion. It protects the item across
    scans, even if an older version recorded the unreadable file. Once
    icloudpd recreates the sidecar, the usual checks apply again.

    If an XMP cannot be verified, its path still counts when checking
    whether two items share a file through hard links. This protects both
    items from `--auto-delete`, even if one photo disappears or its tracking
    record expires. Unrelated items remain eligible for cleanup.
    [`--prune-orphans`](prune-orphans-parameter) keeps its own fingerprints
    and quarantine rules.

    When another original takes over a tracked XMP path, pruning carries the
    fingerprint over to the new original if the XMP has hard links, rendering
    fails or `--auto-delete` already protects the new original. Otherwise,
    reusing an ordinary XMP file alone does not add the new original to the
    pruning snapshot. Tracking of the media file is unchanged.

    A symbolic link makes the path unsafe for `--auto-delete` and can cause
    icloudpd to skip local deletion for the run. An unavailable manifest
    prevents changes to existing sidecars. Refreshing an untracked sidecar
    does not enroll it in `--prune-orphans`.

    Two Photos entries can share one original and the same sidecar path, even with
    `--file-match-policy name-id7`. If their exported metadata differs, icloudpd
    warns once per path. The lexicographically lowest iCloud asset record name
    seen in this run wins. A later entry can only replace a sidecar still unchanged
    since icloudpd wrote it. Filters such as `--recent`, `--until-found` and
    `--album` can hide the winning entry, so a filtered run may write different
    metadata from a full run.

    With `--delete-after-download` or `--keep-icloud-recent-days`, icloudpd keeps
    the item in iCloud if reading, rendering or writing its XMP failed or a
    conflict is already known for that path. An unreadable XML file or a link
    to an empty or missing file stays untouched and blocks deletion on each
    run, including simulated deletion with `--dry-run`. To unblock the item,
    repair or remove only the damaged `.xmp` file. Leave the photo or video
    in place. icloudpd recreates a missing sidecar the next time it exports
    that item. If the warning says the encoding is unsupported, keep the
    original and use your XMP editor to export a UTF-8 copy at the sidecar
    path. An empty ordinary file can be filled and verified before deletion.

    A version change, updated metadata or a readable sidecar from another
    tool does not prevent deletion.
    If the same entry appears in two albums with different XMP metadata,
    icloudpd refreshes its unchanged export with the last version seen and
    skips further deletion attempts for that path during the run.

    Before deletion, icloudpd checks that an XMP it wrote during this run is
    still present and unchanged. If a refused deletion or listing retry sees
    the same entry again with unchanged metadata after its XMP disappeared,
    icloudpd writes it again.
    If that export was edited or disappears just before deletion, the asset
    stays in iCloud. For a sidecar from another tool, icloudpd checks that it
    still contains readable XML before each deletion attempt, including retries
    and `--dry-run`. Valid edits are preserved. If the file disappears, becomes
    empty or can no longer be parsed, icloudpd keeps the item in iCloud.
    If an icloudpd export replaces that third-party file before a retry, it
    must match the expected export and link identity for deletion to proceed.

    With `--xmp-sidecar --dry-run`, icloudpd remembers media it would have saved
    earlier in the run when resolving matching file names and size suffixes.
    This keeps simulated XMP conflicts and iCloud deletions in step with those
    paths while leaving the destination unchanged. A simulated download has no
    EXIF bytes to inspect, so with `--set-exif-datetime` a later size mismatch
    conservatively receives a size suffix.

    After a confirmed iCloud deletion, icloudpd protects that entry's XMP
    for the rest of the run, including automatic retries of interrupted listings.
    If that export disappears before another entry sharing its path is processed,
    the other entry remains in iCloud.
    If the connection fails during deletion and the result is uncertain, icloudpd
    stops with exit code 1 without retrying the request. On a subsequent run,
    the remaining entry can replace that XMP with its own metadata.

    ```{versionadded} 1.25.0
    ```

(xmp-sidecar-only-parameter)=
`--xmp-sidecar-only`

:   Only writes the XMP sidecar files, next to where the photos and videos would be downloaded, without downloading them. Useful to add sidecars to a copy of the library that uses the same folder layout and file names as icloudpd. The sidecars follow icloudpd's own layout, so they won't land next to a copy with a different structure (e.g. a camera `DCIM` folder). Implies [`--xmp-sidecar`](xmp-sidecar-parameter).

    Cannot be combined with `--delete-after-download`, `--keep-icloud-recent-days`, `--prune-orphans`, `--until-found` or `--only-print-filenames`. Without the media files, two assets with the same name in one folder share a sidecar, so prefer a `--folder-structure` that keeps them apart.

    ```{versionadded} 1.34.0
    ```

(smtp-parameter)=
`--smtp-username X`, `--smtp-password X`, `--smtp-host X`, `--smtp-port X`, `--smtp-no-tls`
    
:   Settings for email notifications when two-factor authentication is required.
    An email is sent whenever iCloud asks for a code, and whenever the [web UI](webui) starts
    waiting for the password (`--password-provider webui`), if `--smtp-username` or
    [`--notification-email`](notification-email-parameter) is set. When both the password and
    the code are entered in the web UI, one email is sent, before the password. With
    [`--login-confirmation webui`](login-confirmation-parameter) the email is sent when
    *Start* is needed; another one follows only for a code that is asked for in the terminal.

    Set [`--webui-url`](webui-url-parameter) to get a link to the web UI in the email.

    - `--smtp-username`, `--smtp-password`: account for the SMTP server. `icloudpd` logs in
      only when both are set.
    - `--smtp-host`: default `smtp.gmail.com`.
    - `--smtp-port`: default `587`.
    - `--smtp-no-tls`: turns off STARTTLS, which is used by default.

(notification-email-parameter)=
`--notification-email X`, `--notification-email-from X`
    
:   Settings for email notification addressing.

    - `--notification-email`: recipient. Default: the SMTP username.
    - `--notification-email-from`: sender. Default: `iCloud Photos Downloader <SMTP username>`,
      or the recipient if there is no SMTP username.

(notification-script-parameter)=
`--notification-script X`
    
:   Path to a script that is run, without arguments, whenever iCloud asks for a
    two-factor authentication code, before `icloudpd` waits for the code. With
    `--password-provider webui` it is also run before the [web UI](webui) waits for the
    password; if the code is entered in the web UI too, it is not run again for the code. With
    [`--login-confirmation webui`](login-confirmation-parameter) it is run when *Start* is
    needed, and again only for a code that is asked for in the terminal.

(skip-created-before-parameter)=
`--skip-created-before X`

:   Does not process assets created before the specified timestamp. The timestamp is an ISO date or date-time, e.g., `2025-06-01` or `2025-06-01T12:00:00+02:00`, or an interval in days backwards from the current date, e.g., `5d` (5 days ago). Only days are supported as interval unit. If an ISO timestamp has no time zone, the local time zone is used.

    ```{versionadded} 1.28.0
    ```

    ```{note}
    The date is when the asset was created, not when it was added to iCloud.
    ```

(skip-created-after-parameter)=
`--skip-created-after X`

:   Does not process assets created after the specified timestamp. The timestamp is an ISO date or date-time, e.g., `2025-06-01` or `2025-06-01T12:00:00+02:00`, or an interval in days backwards from the current date, e.g., `5d` (5 days ago). Only days are supported as interval unit. If an ISO timestamp has no time zone, the local time zone is used.

    ```{versionadded} 1.29.0
    ```

    ```{note}
    To process a date range, combine it with `--skip-created-before`, which sets the start of the range: `--skip-created-before 2025-04-01 --skip-created-after 2025-10-01` processes assets created between April 1 and October 1, 2025. `--skip-created-before` must be earlier than `--skip-created-after`, otherwise `icloudpd` exits with code 2.
    ```

    ```{note}
    The date is when the asset was created, not when it was added to iCloud.
    ```

(help-parameter)=
`--help`, `-h`

:   Shows a summary of all options and exits. Also shown when `icloudpd` is run without any options.

    Global option. Can't be combined with [`--version`](version-parameter).

(threads-num-parameter)=
`--threads-num X`

:   Has no effect: downloads always use one thread. Kept for compatibility and will be removed in a future version.

    Global option.

    ```{deprecated} 1.7.0
    ```

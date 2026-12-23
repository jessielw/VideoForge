# Notifications and actions

## Notifications

On **Settings → Notifications**, add a named destination using an Apprise URL and select the events it should receive: job done, job failed, job canceled, queue finished, or node offline during a job. Use the destination's test control to check delivery before starting a long queue. Services include Discord, ntfy, Telegram, and email; see [Apprise's service documentation](https://github.com/caronc/apprise/wiki) for each URL format.

Notifications run on their own worker, so a slow service does not hold up encoding. Failed sends are retried and logged by destination name. Destination URLs can contain credentials; keep them out of screenshots and shared logs. An invalid output is a job-failed notification.

**Node offline during a job** is sent when a [node](configuration/nodes.md#when-the-connection-is-lost) with a running job has been away for 2 minutes. It names the jobs, and comes once each time the node goes away. New destinations have it on; tick it on the ones you already had. Actions don't run on it.

## Actions

Settings → Actions: what VideoForge does after a job ends or the queue finishes. Each action has a kind, a target and the events it runs on (job done, job failed, job canceled, queue finished).

| Kind | Target | What it does |
| --- | --- | --- |
| Run a command | a command line | Runs it (no shell). |
| Move the output | a folder | Moves the job's output into it. The actions after it see the new path. |
| Copy the output | a folder | Copies the output into it. |
| Send a webhook | an `http(s)://` URL | POSTs the event as JSON (below); retried twice. |
| Shut down the computer | seconds to wait (default 60) | Powers off when the queue finishes. |
| Put the computer to sleep | seconds to wait (default 60) | Sleeps when the queue finishes. |

A job's actions run in the order they're listed, one after another, on a thread of their own, so the queue never waits for them. One that fails doesn't stop the next. Each outcome goes to:

- the job's log (`Action 'To library': moved to D:\Library\Show.S01E01.mkv`),
- the app log,
- the queue-wide `events.jsonl` as an `action.finished` event (docs/job-record.md).

## Tokens

Commands and folders can use `{tokens}`. Write `{{` and `}}` for a literal brace. An unknown token is refused when the action is saved.

After a job: `{output}`, `{output_dir}`, `{output_name}`, `{output_stem}`, `{source}`, `{source_dir}`, `{work_dir}` (the source's), `{job_dir}` (the job's folder in it: its encodes, log and record), `{record}` (the job record), `{name}`, `{label}`, `{job}` (its id), `{status}` (done, invalid, failed, skipped, cancelled). A token the job doesn't have (no output) is empty. With Settings → Work folders on, a done job's `{work_dir}` is already deleted when its actions run, and `{record}` is the copy in `<data folder>/records/`.

When the queue finishes: `{status}` (finished, or stopped with jobs still queued), `{jobs}`, `{done}`, `{failed}`, `{left}`, `{took}`.

An action for both a job's end and the queue's can use only `{status}`.

## Commands

The command line is split into arguments first (Windows rules on Windows: `"..."` groups words, backslashes are path separators), and the tokens are filled into each argument afterwards. So a file name with spaces or quotes stays one argument and is never read by a shell. For pipes, redirection or a batch file's built-ins, run the shell yourself:

```text
"C:\Tools\scan.exe" --library Movies --file "{output}"
cmd /c echo {name} done >> D:\done.txt
```

A command still running after an hour is stopped and the action fails. A failed command's exit code and the end of its output go in the job's log.

**Commands are off unless videoforge.toml allows them:**

```toml
[actions]
commands = true
```

The [login](configuration/login.md) is optional and skips local addresses by default: anyone who can reach the page without logging in could add a command. The shipped `videoforge.toml` turns commands on (VideoForge listens on this machine only); the Docker image's turns them off. Turn them on there in a `videoforge.local.toml` only if no one else can reach it.

## Shut down and sleep

Both run only when the queue finishes with nothing left (a queue stopped with jobs still queued does nothing), and only where commands are allowed (above). Put them last in the list: the sleep action waits out its delay on the actions thread, so actions after it would be held up.

Shut down uses the system's own `shutdown` with the delay, so you can cancel it in time (`shutdown /a` on Windows, `shutdown -c` on Linux). Sleep waits the delay, then suspends (`pmset sleepnow` on macOS, `systemctl suspend` on Linux). On Windows, sleep goes to hibernate instead when hibernation is on (`powercfg /h off` turns it off). In Docker these act on the container, not the host.

## Move and copy

The folder is made when it's missing. The file goes to `<name>.partial` first and is renamed when it's complete, so a library scanner never sees half a file (a move on the same disk is just a rename). A file already there is left alone and the action fails, unless "Replace a file already there" is on. Moving the output doesn't change the job record, which keeps the path the run wrote.

## Webhook body

```jsonc
{
  "event": "job_done", // job_done, job_failed, job_cancelled
  "title": "Job done",
  "job": {
    "id": "a1b2c3d4e5f6",
    "name": "Show.S01E01.mkv",
    "label": "",
    "status": "done",
    "source": "D:\\src\\Show.S01E01.mkv",
    "output": "D:\\out\\Show.S01E01.mkv", // after a move: where it is now; null when there's none
    "work_dir": "D:\\src\\Show.S01E01.mkv_tmp",
    "job_dir": "D:\\src\\Show.S01E01.mkv_tmp\\main",
    "record": "D:\\src\\Show.S01E01.mkv_tmp\\main\\Show.S01E01.mkv.videoforge.json", // null when none was written
    "error": null,
    "seconds": 1834.2,
  },
}
```

When the queue finishes:

```jsonc
{
  "event": "queue_finished",
  "title": "Queue finished",
  "queue": {
    "status": "finished",
    "jobs": 4,
    "done": 3,
    "left": 0,
    "seconds": 7202.5,
  },
}
```

A 2xx answer counts as sent. Anything else (or no answer in 30 seconds) is tried again after 2 and 4 seconds.

For anything actions can't do, write a [plugin](plugins.md).

# Rule sets

A rule set is a Python policy for deciding which tracks go into an output and how the result is checked. VideoForge supplies the discovery, probing, encoding, muxing, and queue engine.

The built-in **manual** rule set keeps tracks in source order and lets the user exclude, reorder, retitle, flag, and encode them. A release group can install its own rule set as a separate package.

## Register a package

Declare a `videoforge.rule_sets` entry point in the rule set package's `pyproject.toml`:

```toml
[project.entry-points."videoforge.rule_sets"]
my_rule_set = "my_rule_set.rule_set:MyRuleSet"
```

Install that package into the Python environment running VideoForge. Once more than one rule set is installed, New jobs and each job's Output tab show a **Rule set** menu. Select its ID in **Settings** or set the top-level configuration key:

```toml
rule_set = "my_rule_set"
```

## Implement the policy

Subclass `videoforge.core.rule_set.RuleSet`. The required `plan(probed, original_language, overrides)` method returns a `Plan`: selected audio and subtitle tracks, actions, titles, flags, chapters, and issues. Missing information that would require guessing should produce a blocking issue.

| Hook or field | Purpose |
| --- | --- |
| `id`, `name`, `container`, `containers` | Rule set identity and supported output containers |
| `plan(...)` | Turn probed inputs and user overrides into a track plan |
| `video_defaults()`, `audio_settings()` | Default processing and encoder configuration |
| `validate_output(plan, output)` | Check a completed job against its plan; a blocking issue makes it invalid |
| `validate_release(info)` | Check an arbitrary release through the CLI `validate` command |

`probed.encode` is the encode the job's output will carry. For a job that encodes its video, it's the planned encode: the output size after crop and resize, and in `video.format` the format the job's encoder writes (`AVC` for x264, `HEVC` for x265, `AV1` for SVT-AV1). For a job given an existing encode, it's that file's probe. A rule set can block an encoder its spec doesn't allow there, before anything is encoded, and check `video.format` again on the muxed file in `validate_output`.

`track_editor`, `track_properties`, `external_subtitles`, and `external_audio` control which editing and external-track features are available. Set `command_edits = False` to stop users editing a job's commands before it runs (the job's **Commands** tab), so every release is made with the commands your settings produce; an edit made under another rule set is reset when a job switches to yours. `output_stem(plan)` controls the base output name when the job's name template doesn't name the file (`core/naming.py`).

Use the current [RuleSet interface](https://github.com/jessielw/VideoForge/blob/main/src/videoforge/core/rule_set.py) and [manual implementation](https://github.com/jessielw/VideoForge/blob/main/src/videoforge/rule_sets/manual.py) as the concrete reference. Rule sets use the core Python types and should be checked when updating VideoForge; they do not have the separately versioned plugin API.

## Ship updates

[Package the rule set as a plugin ZIP](../plugins.md#a-rule-set-as-a-plugin) and put it in a [plugin repository](../plugin-repositories.md#publish-your-own): its users are then told about each new version, and install it from Settings. Set `min_app` to the oldest VideoForge the rule set works with.

## Rule sets, templates, and plugins

A template saves user settings without a source. A rule set defines planning and validation policy. A plugin responds to lifecycle events after the queue emits them. Choose the smallest extension point that expresses the behavior you need.

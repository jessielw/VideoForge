"""A node: a machine that runs jobs for a VideoForge (the hub) elsewhere. `videoforge node` starts one.

It has no page and opens no port: it connects to the hub, takes a job's spec and plan, and runs them with its own
tools (core's run_job), telling the hub what happens as it happens. docs/configuration/nodes.md is the user's side.
"""

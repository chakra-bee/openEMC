# Intention: command-line entry points (registered in pyproject):
#   openemc-viewer   -> viewer.app
#   openemc-run      -> pipeline.orchestrator (headless scenario execution)
#   openemc-import   -> odb.reader sanity check + summary printout
# No logic here beyond argument parsing and dispatch.

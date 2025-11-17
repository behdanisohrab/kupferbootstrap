from .cli import cmd_binary
from .clean import cmd_prune_binary_repos

cmd_binary.command("prune")(cmd_prune_binary_repos)

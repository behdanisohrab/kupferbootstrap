from .cli import cmd_binary
from .clean import cmd_prune

cmd_binary.add_command(cmd_prune)

from django.core.management.base import BaseCommand, CommandError

from apps.assistant.runs import prune_investigations


class Command(BaseCommand):
    help = "Remove a batch of expired unsaved investigations and technical traces."

    def add_arguments(self, parser):
        parser.add_argument("--batch-size", type=int, default=1000)

    def handle(self, *args, **options):
        try:
            runs, traces = prune_investigations(batch_size=options["batch_size"])
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"Removed {runs} expired unsaved runs and {traces} additional expired traces.")

from django.core.management.base import BaseCommand, CommandError

from bkmonitor.aiops.incident.document_receipt import DocumentNotReady, send_confirmed_receipt


class Command(BaseCommand):
    help = "核对指定租户业务的故障主文档并补发 BKFara 链接回执；不会重放原通知或创建故障。"

    def add_arguments(self, parser):
        parser.add_argument("--tenant", required=True)
        parser.add_argument("--biz-id", required=True, type=int)
        parser.add_argument("--incident-id", required=True, type=int)

    def handle(self, *args, **options):
        tenant, biz, incident = options["tenant"], options["biz_id"], options["incident_id"]
        if not tenant.strip() or biz <= 0 or incident <= 0:
            raise CommandError("Expected tenant, positive business ID and incident ID")
        try:
            send_confirmed_receipt(tenant, biz, incident)
        except DocumentNotReady as exc:
            raise CommandError(str(exc)) from exc
        return "Sent confirmed monitor document to BKFara"

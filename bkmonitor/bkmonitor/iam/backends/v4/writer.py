"""Monitor authorization-role payloads; dual-write policy belongs to the shared engine."""

from datetime import timedelta

from django.utils import timezone

from bkmonitor.iam.definitions.roles import Roles
from iam_engine.migration.grant_config import AuthorizationGrantConfig
from iam_engine.provider.capabilities import PreparedAuthorizationGrant


class V4AuthorizationWriter:
    def __init__(self, provider, *, tenant_id, operator, expired_at=None):
        self.provider = provider
        self.tenant_id = tenant_id
        self.operator = operator
        self.expired_at = expired_at
        self.last_error = None

    def grant_resource_creator_actions(self, application):
        try:
            return self.grant_prepared(self.prepare_resource_creator_actions(application))
        except Exception as error:
            self.last_error = error
            raise

    def prepare_resource_creator_actions(self, application, *, expired_at=None):
        return self._prepare_grant(
            application["type"], application["id"], Roles.SPACE_OPERATOR.id, application["creator"], expired_at
        )

    def grant_space_access(self, *, space_id: str, subject_id: str, space_name: str = ""):
        # 只授业务访问，不授 space_viewer/space_operator 隐含的空间数据查看和管理权限。
        return self.grant_prepared(self._prepare_grant("space", space_id, Roles.SPACE_ACCESS.id, subject_id))

    def _prepare_grant(self, resource_type, resource_id, role_id, subject_id, expired_at=None):
        codec = self.provider.codec
        resource_id = codec.encode_resource_id(resource_type, resource_id)
        resource_type = codec.encode_resource_type(resource_type)
        role_id = codec.encode_role(role_id)
        expiry = self.expired_at if expired_at is None else expired_at
        if expiry is None:
            config = AuthorizationGrantConfig.from_settings()
            expiry = int((timezone.now() + timedelta(days=config.v4_expire_days)).timestamp())
        return PreparedAuthorizationGrant(
            payload=[
                {
                    "subject": {"type": "user", "id": subject_id},
                    "role_id": role_id,
                    "related_resource_type_id": resource_type,
                    "resources": [{"type": resource_type, "id": resource_id}],
                    "expired_at": expiry,
                }
            ],
            role_id=role_id,
            expired_at=expiry,
        )

    def grant_prepared(self, prepared):
        return self.provider._get_client(self.tenant_id).add_authorization(
            items=prepared.payload, operator=self.operator
        )

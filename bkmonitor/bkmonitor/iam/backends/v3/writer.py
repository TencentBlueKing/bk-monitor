"""V3 authorization payload mapping, without dual-stack orchestration."""

from iam.auth.models import Action, ApiBatchAuthRequest, ApiBatchAuthResourceWithPath, Subject

from iam_engine.exceptions import ProviderError


class V3AuthorizationWriter:
    def __init__(self, provider, *, tenant_id="system", operator=""):
        self.provider = provider
        self.tenant_id = tenant_id
        self.operator = operator
        self.last_error = None

    def grant_resource_creator_actions(self, application):
        p = self.provider
        try:
            result = p._get_client(self.tenant_id).grant_resource_creator_actions(
                {
                    "system": p.system_id,
                    "type": p.codec.encode_resource_type(application["type"]),
                    "id": p.codec.encode_resource_id(application["type"], str(application["id"])),
                    "name": application.get("name") or application["id"],
                    "creator": application["creator"],
                }
            )
            if isinstance(result, tuple) and result and not result[0]:
                raise ProviderError(str(result[1]) if len(result) > 1 else "IAM V3 creator grant failed")
            return result
        except Exception as error:
            self.last_error = error
            raise

    def grant_space_access(self, *, space_id: str, subject_id: str, space_name: str = ""):
        # 空间是已有资源，使用路径授权只写 view_business，不触发空间创建者的整组权限。
        provider = self.provider
        codec = provider.codec
        resource_type = codec.encode_resource_type("space")
        resource_id = codec.encode_resource_id("space", space_id)
        request = ApiBatchAuthRequest(
            system=provider.system_id,
            subject=Subject("user", subject_id),
            actions=[Action(codec.encode_action("view_business"))],
            resources=[
                ApiBatchAuthResourceWithPath(
                    system=provider.system_id,
                    type=resource_type,
                    paths=[[{"type": resource_type, "id": resource_id, "name": space_name or resource_id}]],
                )
            ],
            operate="grant",
            asynchronous=False,
        )
        return provider._get_client(self.tenant_id).batch_grant_or_revoke_path_permission(request)

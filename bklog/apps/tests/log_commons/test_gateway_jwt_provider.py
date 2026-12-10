from unittest.mock import Mock, patch

from django.test import RequestFactory, SimpleTestCase

from apps.middleware.apigw import ApiGatewayJWTProvider


class TestApiGatewayJWTProvider(SimpleTestCase):
    def test_uses_configured_algorithm_when_header_declares_another(self):
        provider = ApiGatewayJWTProvider(
            jwt_key_name="HTTP_X_BKAPI_JWT",
            default_gateway_name="example-gateway",
            algorithm="RS512",
            allow_invalid_jwt_token=False,
            public_key_provider=Mock(),
        )
        request = RequestFactory().get("/", HTTP_X_BKAPI_JWT="synthetic-token")
        claims = {"app": {"verified": True}}
        with (
            patch.object(provider, "_decode_jwt_header", return_value={"alg": "RS256"}),
            patch("apps.middleware.apigw.CustomCachePublicKeyProvider") as key_provider,
            patch.object(provider, "_decode_jwt", return_value=claims) as decode,
        ):
            key_provider.return_value.provide.return_value = "example-key"
            result = provider.provide(request)

        decode.assert_called_once_with("synthetic-token", "example-key", "RS512")
        self.assertEqual(result.payload, claims)

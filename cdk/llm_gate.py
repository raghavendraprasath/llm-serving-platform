"""LlmGate: Week 10's MailGate, reused for the model. Cognito machine tokens with one scope.

What it creates:
  * a Cognito user pool, used only as the home of the identity provider (there are no human users);
  * a RESOURCE SERVER called "llm" with one scope, llm/chat;
  * a domain, which is where the token endpoint lives;
  * one app client for MACHINES (OAuth "client credentials") that may ask for llm/chat.

What is different from Week 10: the front door is our FastAPI gateway on an ALB, not API Gateway, so there
is no Cognito authorizer to attach. The gateway checks the token itself (services/gateway/auth.py) against
the pool's public keys, using the issuer URL this construct exposes.
"""
import aws_cdk as cdk
from aws_cdk import aws_cognito as cognito
from constructs import Construct


class LlmGate(Construct):
    SCOPE = "llm/chat"

    def __init__(self, scope: Construct, construct_id: str, token_hours: int = 12):
        super().__init__(scope, construct_id)

        self.pool = cognito.UserPool(
            self, "Pool",
            user_pool_name="info7375-llm-gate",
            self_sign_up_enabled=False,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )

        chat = cognito.ResourceServerScope(scope_name="chat", scope_description="Send chat requests to the model")
        self.resource_server = self.pool.add_resource_server("LlmServer", identifier="llm", scopes=[chat])

        # The token endpoint lives under this domain. The account id keeps the prefix unique in the Region.
        self.domain = self.pool.add_domain(
            "Domain",
            cognito_domain=cognito.CognitoDomainOptions(domain_prefix=f"info7375-llm-{cdk.Aws.ACCOUNT_ID}"),
        )

        self.client = self.pool.add_client(
            "ChatClient",
            user_pool_client_name="info7375-chat-client",
            generate_secret=True,
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(client_credentials=True),
                scopes=[cognito.OAuthScope.resource_server(self.resource_server, chat)],
            ),
            # Long enough for a token handed out in the morning to last through an
            # afternoon load test; Cognito allows 5 minutes to 24 hours.
            access_token_validity=cdk.Duration.hours(token_hours),
        )

    @property
    def issuer(self) -> str:
        """What the gateway checks the token's `iss` claim against."""
        return f"https://cognito-idp.{cdk.Aws.REGION}.amazonaws.com/{self.pool.user_pool_id}"

    @property
    def token_endpoint(self) -> str:
        return self.domain.base_url() + "/oauth2/token"

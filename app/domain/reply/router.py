from __future__ import annotations

from datetime import datetime
from typing import Dict, List

import requests

from config import SLACK_WEBHOOK_URL


class ReplyRouter:
    """Route reply side effects such as referrals and Slack notifications."""

    def __init__(self, *, slack_webhook_url: str = SLACK_WEBHOOK_URL, requests_module=requests):
        self.slack_webhook_url = slack_webhook_url
        self.requests = requests_module

    def process_referrals(
        self,
        referrals: List[Dict],
        company_id: int,
        source_lead_id: int,
        cursor,
    ):
        """
        Route extracted referrals into the pipeline.

        - If the referred person has an email: insert as new lead (status=contact_found)
          so the qualification agent can score and route them.
        - If no email but company name is known: store as a note on the company for
          manual follow-up.
        - Skips referrals already in the leads table.
        """
        for ref in referrals:
            email_addr = (ref.get("email") or "").strip().lower()
            name = ref.get("name", "").strip()
            company_name = ref.get("company", "").strip()
            title = ref.get("title", "").strip()

            if email_addr:
                cursor.execute("SELECT id FROM leads WHERE LOWER(email) = ?", (email_addr,))
                if cursor.fetchone():
                    print(f"      ⏭️  Referral already in pipeline: {email_addr}")
                    continue

                parts = name.split(" ", 1)
                first_name = parts[0] if parts else name
                last_name = parts[1] if len(parts) > 1 else ""

                cursor.execute(
                    """
                    INSERT INTO leads
                    (company_id, company_domain, first_name, last_name, email, job_title,
                     status, updated_at)
                    SELECT ?, domain, ?, ?, ?, ?, 'contact_found', ?
                    FROM companies WHERE id = ?
                    """,
                    (
                        company_id,
                        first_name,
                        last_name,
                        email_addr,
                        title or "Unknown",
                        datetime.now().isoformat(),
                        company_id,
                    ),
                )

                print(f"      ✅ Referral added to pipeline: {name} <{email_addr}>")
            elif company_name:
                cursor.execute(
                    """
                    UPDATE companies
                    SET notes = COALESCE(notes || ' | ', '') || ?
                    WHERE id = ?
                    """,
                    (
                        f"Referral from lead {source_lead_id}: {name} @ {company_name} ({title})",
                        company_id,
                    ),
                )
                print(f"      📝 Referral saved as note: {name} @ {company_name}")

    @staticmethod
    def _build_slack_message(classification: str, lead: Dict, reply: Dict) -> Dict:
        emoji_map = {
            "interested": "🎯",
            "referral": "🔗",
            "other": "⚠️",
        }
        emoji = emoji_map.get(classification, "📧")

        return {
            "text": f"{emoji} Reply from {lead.get('first_name')} {lead.get('last_name')}",
            "blocks": [
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"{emoji} *{classification.upper()}* — {lead.get('first_name')} {lead.get('last_name')}",
                    },
                },
                {
                    "type": "section",
                    "fields": [
                        {"type": "mrkdwn", "text": f"*Company:*\n{lead.get('company_name')}"},
                        {"type": "mrkdwn", "text": f"*Title:*\n{lead.get('job_title')}"},
                    ],
                },
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"*Reply:*\n```{reply.get('body', '')[:200]}```",
                    },
                },
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"<http://localhost:8080/leads/{lead.get('id')}|Bekijk in dashboard>",
                    },
                },
            ],
        }

    def post_slack_alert(self, classification: str, lead: Dict, reply: Dict):
        """
        Post Slack alert for interested/referral/other classifications.

        Args:
            classification: Reply type
            lead: Lead data
            reply: Original reply data
        """
        if not self.slack_webhook_url:
            return

        if classification not in ["interested", "referral", "other"]:
            return

        message = self._build_slack_message(classification, lead, reply)

        try:
            response = self.requests.post(self.slack_webhook_url, json=message, timeout=5)
            response.raise_for_status()
            print(f"✅ Slack alert posted for {classification}")
        except self.requests.exceptions.Timeout as exc:
            print(f"⚠️ notification_failed_timeout: {exc}")
        except self.requests.exceptions.HTTPError as exc:
            status_code = exc.response.status_code if exc.response is not None else "unknown"
            print(f"⚠️ notification_failed_http: status={status_code} error={exc}")
        except self.requests.exceptions.ConnectionError as exc:
            err = str(exc).lower()
            dns_markers = (
                "name or service not known",
                "temporary failure in name resolution",
                "nodename nor servname provided",
                "getaddrinfo failed",
            )
            if any(marker in err for marker in dns_markers):
                print(f"⚠️ notification_failed_dns: {exc}")
            else:
                print(f"⚠️ notification_failed_connection: {exc}")
        except Exception as exc:
            print(f"⚠️ notification_failed_unknown: {exc}")

"""
SalesAgent V4 — Email Tracking Module

Link tracking:
  - URL rewriting: all links wrapped with tracking wrapper
  - Click logged to events table
  - Allows click-through monitoring

Note: tracking pixel (open detection) has been removed — emails are sent clean.
"""

import uuid
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.database import db_connection


def wrap_tracking_link(url: str, email_id: int, link_label: str = None) -> str:
    """
    Wrap URL with tracking wrapper.

    Args:
        url: Original link URL
        email_id: Email to track
        link_label: Optional label for link categorization

    Returns:
        Wrapped tracking URL
    """
    
    link_id = str(uuid.uuid4())[:8]
    label = link_label or "link"
    
    # URL-encode the original URL as parameter
    import urllib.parse
    encoded_url = urllib.parse.quote(url, safe='')
    
    # Build tracking link
    tracking_link = f"https://salesagent.local/click/{email_id}/{link_id}/{label}/{encoded_url}"
    
    return tracking_link


def log_open_event(email_id: int, user_agent: str = None, ip_address: str = None):
    """
    Log pixel open event to events table.

    Args:
        email_id: Email that was opened
        user_agent: Browser user agent
        ip_address: Recipient IP address
    """
    
    with db_connection() as conn:
        cursor = conn.cursor()
        
        # Get email details
        cursor.execute("""
            SELECT lead_id, company_id FROM emails WHERE id = ?
        """, (email_id,))
        
        result = cursor.fetchone()
        if not result:
            return
        
        lead_id, company_id = result
        
        # Build event metadata
        meta = f"ua={user_agent[:100] if user_agent else 'unknown'} | ip={ip_address or 'unknown'}"
        
        # Log event
        cursor.execute("""
            INSERT INTO events (email_id, lead_id, company_id, event_type, occurred_at, meta)
            VALUES (?, ?, ?, 'open', ?, ?)
        """, (email_id, lead_id, company_id, datetime.now().isoformat(), meta))


def log_click_event(
    email_id: int, link_url: str, user_agent: str = None, ip_address: str = None
):
    """
    Log link click event to events table.

    Args:
        email_id: Email containing link
        link_url: Clicked link URL
        user_agent: Browser user agent
        ip_address: Recipient IP address
    """
    
    with db_connection() as conn:
        cursor = conn.cursor()
        
        # Get email details
        cursor.execute("""
            SELECT lead_id, company_id FROM emails WHERE id = ?
        """, (email_id,))
        
        result = cursor.fetchone()
        if not result:
            return
        
        lead_id, company_id = result
        
        # Build event metadata
        meta = f"url={link_url[:200]} | ua={user_agent[:100] if user_agent else 'unknown'} | ip={ip_address or 'unknown'}"
        
        # Log event
        cursor.execute("""
            INSERT INTO events (email_id, lead_id, company_id, event_type, occurred_at, meta)
            VALUES (?, ?, ?, 'click', ?, ?)
        """, (email_id, lead_id, company_id, datetime.now().isoformat(), meta))

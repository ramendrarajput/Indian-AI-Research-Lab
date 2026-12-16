"""Streamlit login gate backed by BRAHMA IdentityAuthService.

Tokens remain in server-side Streamlit session state and are never rendered.
No public self-registration or default account is provided.
"""
from __future__ import annotations

import os
import streamlit as st

from ENGINEERING.CORE.IMPLEMENTATION.identity_auth import (
    AuthenticationError,
    IdentityAuthService,
)


def _service() -> IdentityAuthService:
    key = os.getenv("BRAHMA_AUTH_SIGNING_KEY")
    if not key:
        raise RuntimeError("BRAHMA_AUTH_SIGNING_KEY is not configured")
    return IdentityAuthService(
        os.getenv("BRAHMA_AUTH_DB", "data/identity.sqlite3"),
        signing_key=key,
    )


def _clear_session() -> None:
    for name in ("brahma_access_token", "brahma_refresh_token", "brahma_principal"):
        st.session_state.pop(name, None)


def require_authenticated_user():
    """Render login when needed; return a verified Principal or stop the app."""
    try:
        auth = _service()
    except Exception:
        st.error("BRAHMA login is not configured. Ask the administrator to configure authentication.")
        st.stop()

    access = st.session_state.get("brahma_access_token")
    refresh = st.session_state.get("brahma_refresh_token")
    principal = None

    if access:
        try:
            principal = auth.principal_from_access_token(access)
        except AuthenticationError:
            if refresh:
                try:
                    pair = auth.refresh(refresh)
                    st.session_state["brahma_access_token"] = pair.access_token
                    st.session_state["brahma_refresh_token"] = pair.refresh_token
                    principal = auth.principal_from_access_token(pair.access_token)
                except AuthenticationError:
                    _clear_session()

    if principal is None:
        st.title("Project BRAHMA — Sign in")
        st.caption("Use the account provisioned by your BRAHMA administrator.")
        with st.form("brahma_login_form", clear_on_submit=True):
            username = st.text_input("Username", max_chars=128)
            password = st.text_input("Password", type="password", max_chars=1024)
            submitted = st.form_submit_button("Sign in", use_container_width=True)
        if submitted:
            try:
                pair = auth.authenticate(username, password)
                principal = auth.principal_from_access_token(pair.access_token)
                st.session_state["brahma_access_token"] = pair.access_token
                st.session_state["brahma_refresh_token"] = pair.refresh_token
                st.rerun()
            except AuthenticationError:
                st.error("Sign-in failed. Check your credentials or try again later.")
        st.stop()

    if "app.access" not in principal.permissions:
        try:
            auth.revoke_session(
                st.session_state.get("brahma_access_token", ""),
                st.session_state.get("brahma_refresh_token", ""),
            )
        except AuthenticationError:
            pass
        _clear_session()
        st.error("This account is authenticated but is not authorized to use the BRAHMA application.")
        st.stop()

    st.session_state["brahma_principal"] = principal
    with st.sidebar:
        st.caption(f"Signed in: {principal.principal_id}")
        if st.button("Sign out", use_container_width=True):
            try:
                auth.revoke_session(
                    st.session_state.get("brahma_access_token", ""),
                    st.session_state.get("brahma_refresh_token", ""),
                )
            except AuthenticationError:
                pass
            finally:
                _clear_session()
            st.rerun()
    return principal

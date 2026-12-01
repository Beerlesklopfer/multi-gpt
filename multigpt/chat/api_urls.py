"""JSON-/SSE-Endpunkte unter /api/ (Agent stream). Namespace ``chat``."""

from django.urls import path

from . import (
    api,
    api_attachments,
    api_collections,
    api_documents,
    api_manage,
    api_music,
    api_projects,
    api_sharing,
    api_speech,
)

urlpatterns = [
    path("conversations/", api.conversation_create, name="api_conversations"),
    path("conversations/<int:pk>/messages/", api.messages, name="api_messages"),
    path("conversations/<int:pk>/branch/", api.branch, name="api_branch"),
    path(
        "conversations/<int:pk>/messages/<int:message_id>/",
        api.message_delete,
        name="api_message_delete",
    ),
    # Chats teilen (RWUD, api_sharing.py)
    path(
        "conversations/<int:pk>/shares/",
        api_sharing.shares,
        name="api_conversation_shares",
    ),
    path(
        "conversations/<int:pk>/shares/<int:share_id>/",
        api_sharing.share_detail,
        name="api_conversation_share_detail",
    ),
    path("conversations/<int:pk>/leave/", api_sharing.leave, name="api_conversation_leave"),
    path("conversations/<int:pk>/copy/", api_sharing.copy, name="api_conversation_copy"),
    path("conversations/<int:pk>/state/", api_sharing.state, name="api_conversation_state"),
    path(
        "conversations/<int:pk>/private/",
        api_sharing.private,
        name="api_conversation_private",
    ),
    path("projects/<int:pk>/shares/", api_sharing.project_shares, name="api_project_shares"),
    path(
        "projects/<int:pk>/shares/<int:share_id>/",
        api_sharing.project_share_detail,
        name="api_project_share_detail",
    ),
    path("projects/<int:pk>/leave/", api_sharing.project_leave, name="api_project_leave"),
    # Projekte (api_projects.py)
    path(
        "conversations/<int:pk>/project/",
        api_projects.conversation_project,
        name="api_conversation_project",
    ),
    path("projects/", api_projects.project_list, name="api_projects"),
    path("projects/<int:pk>/", api_projects.project_detail, name="api_project_detail"),
    path("models/", api.models_list, name="api_models"),
    # Anhänge im Chat (Bilder einfügen, Dateien hochladen)
    path("attachments/", api_attachments.upload, name="api_attachments"),
    path("attachments/<int:pk>/", api_attachments.detail, name="api_attachment_detail"),
    path(
        "attachments/<int:pk>/copy/",
        api_attachments.copy_to_draft,
        name="api_attachment_copy",
    ),
    # Musik (M11, api_music.py)
    path("music/lyrics/", api_music.lyrics, name="api_music_lyrics"),
    path("music/<int:pk>/", api_music.status, name="api_music_status"),
    path("music/<int:pk>/cancel/", api_music.cancel, name="api_music_cancel"),
    path("music/<int:pk>/again/", api_music.again, name="api_music_again"),
    # Sprache (M10, api_speech.py)
    path("speech/transcribe/", api_speech.transcribe, name="api_speech_transcribe"),
    path("speech/voices/", api_speech.voices, name="api_speech_voices"),
    path("messages/<int:pk>/speak/", api_speech.speak, name="api_message_speak"),
    path("mcp-servers/", api.mcp_servers_list, name="api_mcp_servers"),
    path("mcp-servers/<int:pk>/reconnect/", api.mcp_server_reconnect, name="api_mcp_reconnect"),
    path(
        "conversations/<int:pk>/tool-calls/confirm/",
        api.tool_confirm,
        name="api_tool_confirm",
    ),
    path(
        "conversations/<int:pk>/tool-calls/<int:tool_call_id>/reconnect/",
        api.tool_reconnect,
        name="api_tool_reconnect",
    ),
    path("providers/status/", api.provider_status, name="api_provider_status"),
    path("mcp-servers/status/", api.mcp_status_view, name="api_mcp_status"),
    path(
        "conversations/<int:pk>/",
        api_manage.conversation_detail,
        name="api_conversation_detail",
    ),
    # Sammlungen (M7, ragui); Upload/Statusliste der Dokumente: api_documents (ingest)
    path("collections/", api_collections.collections, name="api_collections"),
    path(
        "collections/<int:pk>/",
        api_collections.collection_detail,
        name="api_collection_detail",
    ),
    path(
        "collections/<int:pk>/shares/",
        api_collections.collection_shares_view,
        name="api_collection_shares",
    ),
    path(
        "collections/<int:pk>/documents/",
        api_documents.collection_documents,
        name="api_collection_documents",
    ),
    path("documents/<int:pk>/", api_collections.document_detail, name="api_document_detail"),
    path(
        "documents/<int:pk>/cancel/",
        api_collections.document_cancel,
        name="api_document_cancel",
    ),
]

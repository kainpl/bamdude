"""Label printers the server talks to itself, over the farm's network (upstream #3612).

A bridge-attached printer (``label_devices`` with a bridge's ``installation_id``) is
reached by the bridge polling us; a network printer here is reached by the server,
as it reaches the farm's 3D printers. ``brother_ql_media`` is the media table,
``brother_ql`` the raster protocol and the conversation.
"""

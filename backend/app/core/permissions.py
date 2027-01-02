"""Permission definitions for the group-based access control system.

This module defines all permissions using a string enum with `resource:action` naming.
Permissions are additive across groups - a user has all permissions from all their groups.
"""

from enum import StrEnum


class Permission(StrEnum):
    """All available permissions in the system.

    Permissions follow the pattern: resource:action
    Actions typically include: read, create, update, delete, plus resource-specific actions.
    """

    # Printers
    PRINTERS_READ = "printers:read"
    PRINTERS_CREATE = "printers:create"
    PRINTERS_UPDATE = "printers:update"
    PRINTERS_DELETE = "printers:delete"
    PRINTERS_CONTROL = "printers:control"  # Start/stop/pause/resume prints
    PRINTERS_FILES = "printers:files"  # Send files to printer
    PRINTERS_AMS_RFID = "printers:ams_rfid"  # Re-read AMS RFID tags
    PRINTERS_CLEAR_PLATE = "printers:clear_plate"  # Confirm plate cleared for next print
    # The printer's own options: print options, AI detection, camera recording, AMS settings. Apart from
    # printers:update, which also edits the printer's record (address, access code), so a key may hold it.
    PRINTERS_OPTIONS = "printers:options"

    # Archives
    # ARCHIVES_READ kept for back-compat with custom roles + as the frontend's
    # download/preview UI gate; the ownership read-split below is what the API
    # routes now enforce (maziggy/bambuddy-security #2). Fresh installs seed the
    # split variants; the migration backfills existing roles.
    ARCHIVES_READ = "archives:read"
    ARCHIVES_READ_OWN = "archives:read_own"
    ARCHIVES_READ_ALL = "archives:read_all"
    ARCHIVES_CREATE = "archives:create"
    ARCHIVES_UPDATE_OWN = "archives:update_own"
    ARCHIVES_UPDATE_ALL = "archives:update_all"
    ARCHIVES_DELETE_OWN = "archives:delete_own"
    ARCHIVES_DELETE_ALL = "archives:delete_all"
    ARCHIVES_REPRINT_OWN = "archives:reprint_own"
    ARCHIVES_REPRINT_ALL = "archives:reprint_all"
    # Bulk hard-delete archives past the auto-purge age threshold (#1008
    # follow-up). Admin-only by default — split from delete_all so a
    # delegated operator can't accidentally cull months of print history.
    ARCHIVES_PURGE = "archives:purge"

    # Queue
    QUEUE_READ = "queue:read"
    QUEUE_READ_OWN = "queue:read_own"
    QUEUE_READ_ALL = "queue:read_all"
    QUEUE_CREATE = "queue:create"
    QUEUE_UPDATE_OWN = "queue:update_own"
    QUEUE_UPDATE_ALL = "queue:update_all"
    QUEUE_DELETE_OWN = "queue:delete_own"
    QUEUE_DELETE_ALL = "queue:delete_all"
    QUEUE_REORDER = "queue:reorder"

    # Library
    LIBRARY_READ = "library:read"
    LIBRARY_READ_OWN = "library:read_own"
    LIBRARY_READ_ALL = "library:read_all"
    LIBRARY_UPLOAD = "library:upload"
    LIBRARY_UPDATE_OWN = "library:update_own"
    LIBRARY_UPDATE_ALL = "library:update_all"
    LIBRARY_DELETE_OWN = "library:delete_own"
    LIBRARY_DELETE_ALL = "library:delete_all"
    # Bulk hard-delete past the trash retention window (#1008). Admin-only by
    # default — separate from delete_all so an operator can't accidentally
    # purge thousands of files. Same axis applies to ARCHIVES_PURGE below.
    LIBRARY_PURGE = "library:purge"
    # Notes (gh#3): viewers can post their own notes without library:update.
    # Edit/delete of someone else's note is enforced at route level.
    LIBRARY_NOTES_WRITE = "library:notes_write"

    # MakerWorld integration (B.5 — 0.5.x cycle). VIEW gates the page +
    # /resolve + /recent-imports. IMPORT additionally lets the user click
    # Import (which downloads and writes a LibraryFile). Split because
    # browsing public MakerWorld metadata is harmless, but a user without
    # cloud-auth + library upload shouldn't trigger downloads.
    MAKERWORLD_VIEW = "makerworld:view"
    MAKERWORLD_IMPORT = "makerworld:import"

    # Manyfold (a self-hosted model library, the second model source). VIEW lets
    # a user browse the configured instance's catalogue through BamDude — what
    # they see is whatever the OAuth application's owner sees there. IMPORT
    # downloads a file into the library. Connecting the instance is
    # ``settings:update``.
    MANYFOLD_VIEW = "manyfold:view"
    MANYFOLD_IMPORT = "manyfold:import"

    # Workshop (WS-13 E13, m194): each domain has its own rights. ``orders:file_prints`` files
    # any print — past or future, own, someone else's or ownerless — under an open order; it
    # opens nothing else of an archive. ``stock:move`` is the flow of goods, ``stock:adjust``
    # the corrections of the books.
    ORDERS_READ = "orders:read"
    ORDERS_CREATE = "orders:create"
    ORDERS_UPDATE = "orders:update"
    ORDERS_DELETE = "orders:delete"
    ORDERS_FILE_PRINTS = "orders:file_prints"
    PRODUCTS_READ = "products:read"
    PRODUCTS_CREATE = "products:create"
    PRODUCTS_UPDATE = "products:update"
    PRODUCTS_DELETE = "products:delete"
    CUSTOMERS_READ = "customers:read"
    CUSTOMERS_CREATE = "customers:create"
    CUSTOMERS_UPDATE = "customers:update"
    CUSTOMERS_DELETE = "customers:delete"
    STOCK_READ = "stock:read"
    STOCK_MOVE = "stock:move"
    STOCK_ADJUST = "stock:adjust"

    # Inventory (Spool Inventory, Spool Catalog, Color Catalog)
    INVENTORY_READ = "inventory:read"
    INVENTORY_CREATE = "inventory:create"
    INVENTORY_UPDATE = "inventory:update"
    INVENTORY_DELETE = "inventory:delete"
    INVENTORY_VIEW_ASSIGNMENTS = "inventory:view_assignments"  # View spool-to-AMS assignments on printer cards
    INVENTORY_FORECAST_READ = "inventory:forecast_read"  # View stock-forecasting / Logistics panel
    INVENTORY_FORECAST_WRITE = "inventory:forecast_write"  # Modify SKU settings + shopping list

    # Smart Plugs
    SMART_PLUGS_READ = "smart_plugs:read"
    SMART_PLUGS_CREATE = "smart_plugs:create"
    SMART_PLUGS_UPDATE = "smart_plugs:update"
    SMART_PLUGS_DELETE = "smart_plugs:delete"
    SMART_PLUGS_CONTROL = "smart_plugs:control"  # Turn on/off

    # Smart Sensors — the environment a farm's printers stand in. A separate
    # resource from smart_plugs on purpose: a sensor has no on/off, no energy
    # and no printer binding, so "smart_plugs:delete" to remove one would be
    # borrowing a name that means something else.
    SMART_SENSORS_READ = "smart_sensors:read"
    SMART_SENSORS_CREATE = "smart_sensors:create"
    SMART_SENSORS_UPDATE = "smart_sensors:update"
    SMART_SENSORS_DELETE = "smart_sensors:delete"

    # Labels. Designing one and printing one are different questions: a design
    # outlives every label made from it, so redrawing it is not a print action.
    LABEL_TEMPLATES_READ = "label_templates:read"
    LABEL_TEMPLATES_WRITE = "label_templates:write"

    # Direct-to-device label printing. A device is a printer on somebody's desk,
    # reached through a bridge that polls us — so POLL is its own permission
    # rather than a read: it mutates (it claims a job), and the key that holds
    # it must reach nothing else.
    LABEL_DEVICES_READ = "label_devices:read"
    LABEL_DEVICES_POLL = "label_devices:poll"
    LABEL_DEVICES_MANAGE = "label_devices:manage"
    LABEL_JOBS_CREATE = "label_jobs:create"

    # Camera
    CAMERA_VIEW = "camera:view"

    # Maintenance
    MAINTENANCE_READ = "maintenance:read"
    MAINTENANCE_CREATE = "maintenance:create"
    MAINTENANCE_UPDATE = "maintenance:update"
    MAINTENANCE_DELETE = "maintenance:delete"

    # Spare parts («Extended maintenance»): reading the catalog, recording a part used,
    # and shaping the catalog itself (groups, characteristics, items).
    SPARE_PARTS_READ = "spare_parts:read"
    SPARE_PARTS_UPDATE = "spare_parts:update"
    SPARE_PARTS_MANAGE = "spare_parts:manage"

    # Saved slice preset bundles (legacy name: Slicer Pipelines)
    PIPELINES_READ = "pipelines:read"
    PIPELINES_WRITE = "pipelines:write"

    # K-Profiles
    KPROFILES_READ = "kprofiles:read"
    KPROFILES_CREATE = "kprofiles:create"
    KPROFILES_UPDATE = "kprofiles:update"
    KPROFILES_DELETE = "kprofiles:delete"

    # Notifications
    NOTIFICATIONS_READ = "notifications:read"
    NOTIFICATIONS_CREATE = "notifications:create"
    NOTIFICATIONS_UPDATE = "notifications:update"
    NOTIFICATIONS_DELETE = "notifications:delete"
    NOTIFICATIONS_USER_EMAIL = "notifications:user_email"  # Receive per-user print email notifications
    NOTIFICATIONS_INBOX = "notifications:inbox"  # Read and manage one's own in-app inbox (spec: notification-center)
    # Notification Templates
    NOTIFICATION_TEMPLATES_READ = "notification_templates:read"
    NOTIFICATION_TEMPLATES_UPDATE = "notification_templates:update"

    # External Links
    EXTERNAL_LINKS_READ = "external_links:read"
    EXTERNAL_LINKS_CREATE = "external_links:create"
    EXTERNAL_LINKS_UPDATE = "external_links:update"
    EXTERNAL_LINKS_DELETE = "external_links:delete"

    # Discovery (network scanning)
    DISCOVERY_SCAN = "discovery:scan"

    # Firmware
    FIRMWARE_READ = "firmware:read"
    FIRMWARE_UPDATE = "firmware:update"

    # AMS History
    AMS_HISTORY_READ = "ams_history:read"

    # Printer Heater History
    PRINTER_SENSOR_HISTORY_READ = "printer_sensor_history:read"

    # Stats/Metrics
    STATS_READ = "stats:read"
    STATS_FILTER_BY_USER = "stats:filter_by_user"

    # System Info
    SYSTEM_READ = "system:read"
    FARM_RESUME = "farm:resume"

    # Settings (admin-level)
    SETTINGS_READ = "settings:read"
    SETTINGS_UPDATE = "settings:update"
    # Installing an update of BamDude: apart from the settings, because from afar it is a group of its own (m345).
    UPDATES_APPLY = "updates:apply"
    SETTINGS_BACKUP = "settings:backup"
    SETTINGS_RESTORE = "settings:restore"

    # Git Backup (admin-level)
    GIT_BACKUP = "git:backup"
    GIT_RESTORE = "git:restore"

    # Cloud Auth (admin-level)
    CLOUD_AUTH = "cloud:auth"
    ORCA_CLOUD_AUTH = "orca_cloud:auth"
    # Connect a 3D Filament Profiles account and look filaments up with it (upstream #2981)
    THREEDFP_AUTH = "threedfp:auth"
    # Connect one's own DrukArmy account (services/drukarmy_connection)
    DRUKARMY_AUTH = "drukarmy:auth"
    # Cloud Link — pairing this instance with the BamDude portal. A different
    # question from CLOUD_AUTH: that one signs us in to somebody else's cloud,
    # this one decides that somebody else's cloud may reach in here.
    CLOUD_LINK_MANAGE = "cloud_link:manage"

    # API Keys (admin-level)
    API_KEYS_READ = "api_keys:read"
    API_KEYS_CREATE = "api_keys:create"
    API_KEYS_UPDATE = "api_keys:update"
    API_KEYS_DELETE = "api_keys:delete"

    # Users (admin-level)
    USERS_READ = "users:read"
    # Narrow read: id + username only, no emails / roles / groups / permission
    # sets. Exists so an id -> name mapping can be resolved without handing out
    # the full user objects. Pairs with STATS_FILTER_BY_USER, which is useless
    # without a way to discover the ids it filters on.
    USERS_READ_SLIM = "users:read_slim"
    USERS_CREATE = "users:create"
    USERS_UPDATE = "users:update"
    USERS_DELETE = "users:delete"

    # Groups (admin-level)
    GROUPS_READ = "groups:read"
    GROUPS_CREATE = "groups:create"
    GROUPS_UPDATE = "groups:update"
    GROUPS_DELETE = "groups:delete"

    # WebSocket connection
    WEBSOCKET_CONNECT = "websocket:connect"


# Permission categories for UI organization
PERMISSION_CATEGORIES = {
    "Printers": [
        Permission.PRINTERS_READ,
        Permission.PRINTERS_CREATE,
        Permission.PRINTERS_UPDATE,
        Permission.PRINTERS_DELETE,
        Permission.PRINTERS_CONTROL,
        Permission.PRINTERS_FILES,
        Permission.PRINTERS_AMS_RFID,
        Permission.PRINTERS_CLEAR_PLATE,
        Permission.PRINTERS_OPTIONS,
    ],
    "Archives": [
        Permission.ARCHIVES_READ,  # legacy — back-compat + frontend download/preview gate
        Permission.ARCHIVES_READ_OWN,
        Permission.ARCHIVES_READ_ALL,
        Permission.ARCHIVES_CREATE,
        Permission.ARCHIVES_UPDATE_OWN,
        Permission.ARCHIVES_UPDATE_ALL,
        Permission.ARCHIVES_DELETE_OWN,
        Permission.ARCHIVES_DELETE_ALL,
        Permission.ARCHIVES_REPRINT_OWN,
        Permission.ARCHIVES_REPRINT_ALL,
        Permission.ARCHIVES_PURGE,
    ],
    "Queue": [
        Permission.QUEUE_READ,  # legacy — back-compat + frontend gate
        Permission.QUEUE_READ_OWN,
        Permission.QUEUE_READ_ALL,
        Permission.QUEUE_CREATE,
        Permission.QUEUE_UPDATE_OWN,
        Permission.QUEUE_UPDATE_ALL,
        Permission.QUEUE_DELETE_OWN,
        Permission.QUEUE_DELETE_ALL,
        Permission.QUEUE_REORDER,
    ],
    "Library": [
        Permission.LIBRARY_READ,  # legacy — back-compat + frontend gate
        Permission.LIBRARY_READ_OWN,
        Permission.LIBRARY_READ_ALL,
        Permission.LIBRARY_UPLOAD,
        Permission.LIBRARY_UPDATE_OWN,
        Permission.LIBRARY_UPDATE_ALL,
        Permission.LIBRARY_DELETE_OWN,
        Permission.LIBRARY_DELETE_ALL,
        Permission.LIBRARY_PURGE,
        Permission.LIBRARY_NOTES_WRITE,
    ],
    "MakerWorld": [
        Permission.MAKERWORLD_VIEW,
        Permission.MAKERWORLD_IMPORT,
    ],
    "Manyfold": [
        Permission.MANYFOLD_VIEW,
        Permission.MANYFOLD_IMPORT,
    ],
    "Orders": [
        Permission.ORDERS_READ,
        Permission.ORDERS_CREATE,
        Permission.ORDERS_UPDATE,
        Permission.ORDERS_DELETE,
        Permission.ORDERS_FILE_PRINTS,
    ],
    "Products": [
        Permission.PRODUCTS_READ,
        Permission.PRODUCTS_CREATE,
        Permission.PRODUCTS_UPDATE,
        Permission.PRODUCTS_DELETE,
    ],
    "Customers": [
        Permission.CUSTOMERS_READ,
        Permission.CUSTOMERS_CREATE,
        Permission.CUSTOMERS_UPDATE,
        Permission.CUSTOMERS_DELETE,
    ],
    "Stock": [
        Permission.STOCK_READ,
        Permission.STOCK_MOVE,
        Permission.STOCK_ADJUST,
    ],
    "Inventory": [
        Permission.INVENTORY_READ,
        Permission.INVENTORY_CREATE,
        Permission.INVENTORY_UPDATE,
        Permission.INVENTORY_DELETE,
        Permission.INVENTORY_VIEW_ASSIGNMENTS,
        Permission.INVENTORY_FORECAST_READ,
        Permission.INVENTORY_FORECAST_WRITE,
    ],
    "Smart Plugs": [
        Permission.SMART_PLUGS_READ,
        Permission.SMART_PLUGS_CREATE,
        Permission.SMART_PLUGS_UPDATE,
        Permission.SMART_PLUGS_DELETE,
        Permission.SMART_PLUGS_CONTROL,
    ],
    "Smart Sensors": [
        Permission.SMART_SENSORS_READ,
        Permission.SMART_SENSORS_CREATE,
        Permission.SMART_SENSORS_UPDATE,
        Permission.SMART_SENSORS_DELETE,
    ],
    "Label Templates": [
        Permission.LABEL_TEMPLATES_READ,
        Permission.LABEL_TEMPLATES_WRITE,
    ],
    "Label Printers": [
        Permission.LABEL_DEVICES_READ,
        Permission.LABEL_DEVICES_POLL,
        Permission.LABEL_DEVICES_MANAGE,
        Permission.LABEL_JOBS_CREATE,
    ],
    "Camera": [
        Permission.CAMERA_VIEW,
    ],
    "Maintenance": [
        Permission.MAINTENANCE_READ,
        Permission.MAINTENANCE_CREATE,
        Permission.MAINTENANCE_UPDATE,
        Permission.MAINTENANCE_DELETE,
    ],
    "Spare Parts": [
        Permission.SPARE_PARTS_READ,
        Permission.SPARE_PARTS_UPDATE,
        Permission.SPARE_PARTS_MANAGE,
    ],
    "Slicer Pipelines": [
        Permission.PIPELINES_READ,
        Permission.PIPELINES_WRITE,
    ],
    "K-Profiles": [
        Permission.KPROFILES_READ,
        Permission.KPROFILES_CREATE,
        Permission.KPROFILES_UPDATE,
        Permission.KPROFILES_DELETE,
    ],
    "Notifications": [
        Permission.NOTIFICATIONS_READ,
        Permission.NOTIFICATIONS_CREATE,
        Permission.NOTIFICATIONS_UPDATE,
        Permission.NOTIFICATIONS_DELETE,
        Permission.NOTIFICATIONS_USER_EMAIL,
        Permission.NOTIFICATIONS_INBOX,
        Permission.NOTIFICATION_TEMPLATES_READ,
        Permission.NOTIFICATION_TEMPLATES_UPDATE,
    ],
    "External Links": [
        Permission.EXTERNAL_LINKS_READ,
        Permission.EXTERNAL_LINKS_CREATE,
        Permission.EXTERNAL_LINKS_UPDATE,
        Permission.EXTERNAL_LINKS_DELETE,
    ],
    "Discovery": [
        Permission.DISCOVERY_SCAN,
    ],
    "Firmware": [
        Permission.FIRMWARE_READ,
        Permission.FIRMWARE_UPDATE,
    ],
    "Stats & History": [
        Permission.AMS_HISTORY_READ,
        Permission.PRINTER_SENSOR_HISTORY_READ,
        Permission.STATS_READ,
        Permission.STATS_FILTER_BY_USER,
    ],
    "System": [
        Permission.FARM_RESUME,
        Permission.SYSTEM_READ,
    ],
    "Settings": [
        Permission.SETTINGS_READ,
        Permission.SETTINGS_UPDATE,
        Permission.UPDATES_APPLY,
        Permission.SETTINGS_BACKUP,
        Permission.SETTINGS_RESTORE,
    ],
    "Backup": [
        Permission.GIT_BACKUP,
        Permission.GIT_RESTORE,
    ],
    "Cloud": [
        Permission.CLOUD_AUTH,
        Permission.ORCA_CLOUD_AUTH,
        Permission.THREEDFP_AUTH,
        Permission.DRUKARMY_AUTH,
        Permission.CLOUD_LINK_MANAGE,
    ],
    "API Keys": [
        Permission.API_KEYS_READ,
        Permission.API_KEYS_CREATE,
        Permission.API_KEYS_UPDATE,
        Permission.API_KEYS_DELETE,
    ],
    "User Management": [
        Permission.USERS_READ,
        Permission.USERS_READ_SLIM,
        Permission.USERS_CREATE,
        Permission.USERS_UPDATE,
        Permission.USERS_DELETE,
        Permission.GROUPS_READ,
        Permission.GROUPS_CREATE,
        Permission.GROUPS_UPDATE,
        Permission.GROUPS_DELETE,
    ],
    "WebSocket": [
        Permission.WEBSOCKET_CONNECT,
    ],
}


# All permissions as a list
ALL_PERMISSIONS = [p.value for p in Permission]


# Default group definitions
DEFAULT_GROUPS = {
    "Administrators": {
        "description": "Full access to all features and settings",
        "permissions": ALL_PERMISSIONS,  # All permissions
        "is_system": True,
    },
    "Operators": {
        "description": "Can control printers, manage queue and archives, view settings",
        "permissions": [
            # Printers - full control
            Permission.PRINTERS_READ.value,
            Permission.PRINTERS_CREATE.value,
            Permission.PRINTERS_UPDATE.value,
            Permission.PRINTERS_DELETE.value,
            Permission.PRINTERS_CONTROL.value,
            Permission.PRINTERS_FILES.value,
            Permission.PRINTERS_AMS_RFID.value,
            Permission.PRINTERS_CLEAR_PLATE.value,
            Permission.PRINTERS_OPTIONS.value,
            # Archives - read farm-wide (BamDude is a shared farm; operators
            # see every operator's prints), write/delete own only. Reprint any
            # archive (m249): queueing or re-slicing a colleague's print, or an
            # ownerless one started at the printer, is ordinary operator work.
            Permission.ARCHIVES_READ.value,  # legacy — frontend download/preview gate
            Permission.ARCHIVES_READ_ALL.value,
            Permission.ARCHIVES_CREATE.value,
            Permission.ARCHIVES_UPDATE_OWN.value,
            Permission.ARCHIVES_DELETE_OWN.value,
            Permission.ARCHIVES_REPRINT_OWN.value,
            Permission.ARCHIVES_REPRINT_ALL.value,
            # Queue - read farm-wide, write/delete own only
            Permission.QUEUE_READ.value,  # legacy — frontend gate
            Permission.QUEUE_READ_ALL.value,
            Permission.QUEUE_CREATE.value,
            Permission.QUEUE_UPDATE_OWN.value,
            Permission.QUEUE_DELETE_OWN.value,
            Permission.QUEUE_REORDER.value,
            # Library - read farm-wide, write/delete own only
            Permission.LIBRARY_READ.value,  # legacy — frontend gate
            Permission.LIBRARY_READ_ALL.value,
            Permission.LIBRARY_UPLOAD.value,
            Permission.LIBRARY_UPDATE_OWN.value,
            Permission.LIBRARY_DELETE_OWN.value,
            Permission.LIBRARY_NOTES_WRITE.value,
            # MakerWorld - browse + import
            Permission.MAKERWORLD_VIEW.value,
            Permission.MAKERWORLD_IMPORT.value,
            Permission.MANYFOLD_VIEW.value,
            Permission.MANYFOLD_IMPORT.value,
            # Orca Cloud — operators need to authenticate so the Slice modal's
            # Orca Cloud preset picker populates. Bambu Cloud (CLOUD_AUTH)
            # stays admin-only (more sensitive account binding).
            Permission.ORCA_CLOUD_AUTH.value,
            # 3D Filament Profiles (upstream #2981): operators add spools, and the
            # lookup in the spool form runs on their own connected account.
            Permission.THREEDFP_AUTH.value,
            # DrukArmy: the people who print connect the accounts they print for.
            Permission.DRUKARMY_AUTH.value,
            # Workshop - full access (orders, catalog, customers, stock)
            Permission.ORDERS_READ.value,
            Permission.ORDERS_CREATE.value,
            Permission.ORDERS_UPDATE.value,
            Permission.ORDERS_DELETE.value,
            Permission.ORDERS_FILE_PRINTS.value,
            Permission.PRODUCTS_READ.value,
            Permission.PRODUCTS_CREATE.value,
            Permission.PRODUCTS_UPDATE.value,
            Permission.PRODUCTS_DELETE.value,
            Permission.CUSTOMERS_READ.value,
            Permission.CUSTOMERS_CREATE.value,
            Permission.CUSTOMERS_UPDATE.value,
            Permission.CUSTOMERS_DELETE.value,
            Permission.STOCK_READ.value,
            Permission.STOCK_MOVE.value,
            Permission.STOCK_ADJUST.value,
            # Inventory - full access
            Permission.INVENTORY_READ.value,
            Permission.INVENTORY_CREATE.value,
            Permission.INVENTORY_UPDATE.value,
            Permission.INVENTORY_DELETE.value,
            Permission.INVENTORY_VIEW_ASSIGNMENTS.value,
            Permission.INVENTORY_FORECAST_READ.value,
            Permission.INVENTORY_FORECAST_WRITE.value,
            # Smart Plugs - full access
            Permission.SMART_PLUGS_READ.value,
            Permission.SMART_PLUGS_CREATE.value,
            Permission.SMART_PLUGS_UPDATE.value,
            Permission.SMART_PLUGS_DELETE.value,
            Permission.SMART_PLUGS_CONTROL.value,
            Permission.SMART_SENSORS_READ.value,
            Permission.SMART_SENSORS_CREATE.value,
            Permission.SMART_SENSORS_UPDATE.value,
            Permission.SMART_SENSORS_DELETE.value,
            # Camera - view
            Permission.CAMERA_VIEW.value,
            # Maintenance - full access
            Permission.MAINTENANCE_READ.value,
            Permission.MAINTENANCE_CREATE.value,
            Permission.MAINTENANCE_UPDATE.value,
            Permission.MAINTENANCE_DELETE.value,
            # Spare parts - read and record a part used
            Permission.SPARE_PARTS_READ.value,
            Permission.SPARE_PARTS_UPDATE.value,
            # Saved slice preset bundles
            Permission.PIPELINES_READ.value,
            Permission.PIPELINES_WRITE.value,
            # K-Profiles - full access
            Permission.KPROFILES_READ.value,
            Permission.KPROFILES_CREATE.value,
            Permission.KPROFILES_UPDATE.value,
            Permission.KPROFILES_DELETE.value,
            # Notifications - full access
            Permission.NOTIFICATIONS_READ.value,
            Permission.NOTIFICATIONS_CREATE.value,
            Permission.NOTIFICATIONS_UPDATE.value,
            Permission.NOTIFICATIONS_DELETE.value,
            Permission.NOTIFICATIONS_USER_EMAIL.value,
            Permission.NOTIFICATIONS_INBOX.value,
            Permission.NOTIFICATION_TEMPLATES_READ.value,
            Permission.NOTIFICATION_TEMPLATES_UPDATE.value,
            # External Links - full access
            Permission.EXTERNAL_LINKS_READ.value,
            Permission.EXTERNAL_LINKS_CREATE.value,
            Permission.EXTERNAL_LINKS_UPDATE.value,
            Permission.EXTERNAL_LINKS_DELETE.value,
            # Discovery
            Permission.DISCOVERY_SCAN.value,
            # Firmware - read only
            Permission.FIRMWARE_READ.value,
            # Stats & History
            Permission.AMS_HISTORY_READ.value,
            Permission.PRINTER_SENSOR_HISTORY_READ.value,
            Permission.STATS_READ.value,
            Permission.STATS_FILTER_BY_USER.value,
            Permission.USERS_READ_SLIM.value,
            Permission.SYSTEM_READ.value,
            # Settings - read only
            Permission.SETTINGS_READ.value,
            # WebSocket
            # Label templates — design the labels, and print them
            Permission.LABEL_TEMPLATES_READ.value,
            Permission.LABEL_TEMPLATES_WRITE.value,
            # ⚠️ Print to a device and see which ones exist, but NOT adopt one.
            # Adopting decides that a printer on somebody's desk may receive our
            # labels, which is an administrator's call, not an operator's.
            Permission.LABEL_DEVICES_READ.value,
            Permission.LABEL_JOBS_CREATE.value,
            Permission.WEBSOCKET_CONNECT.value,
        ],
        "is_system": True,
    },
    "Viewers": {
        "description": "Read-only access to printers, archives, and queue",
        "permissions": [
            # Read-only access — farm-wide reads (see all operators' items),
            # keeping the legacy flags as the frontend download/preview gate.
            Permission.PRINTERS_READ.value,
            Permission.ARCHIVES_READ.value,
            Permission.ARCHIVES_READ_ALL.value,
            Permission.QUEUE_READ.value,
            Permission.QUEUE_READ_ALL.value,
            Permission.LIBRARY_READ.value,
            Permission.LIBRARY_READ_ALL.value,
            Permission.LIBRARY_NOTES_WRITE.value,
            Permission.MAKERWORLD_VIEW.value,
            Permission.MANYFOLD_VIEW.value,
            Permission.ORDERS_READ.value,
            Permission.PRODUCTS_READ.value,
            Permission.CUSTOMERS_READ.value,
            Permission.STOCK_READ.value,
            Permission.INVENTORY_READ.value,
            Permission.INVENTORY_VIEW_ASSIGNMENTS.value,
            Permission.INVENTORY_FORECAST_READ.value,
            Permission.SMART_PLUGS_READ.value,
            Permission.SMART_SENSORS_READ.value,
            Permission.CAMERA_VIEW.value,
            Permission.MAINTENANCE_READ.value,
            Permission.SPARE_PARTS_READ.value,
            Permission.PIPELINES_READ.value,
            Permission.KPROFILES_READ.value,
            Permission.NOTIFICATIONS_READ.value,
            Permission.NOTIFICATIONS_INBOX.value,
            Permission.NOTIFICATION_TEMPLATES_READ.value,
            Permission.EXTERNAL_LINKS_READ.value,
            Permission.FIRMWARE_READ.value,
            Permission.AMS_HISTORY_READ.value,
            Permission.PRINTER_SENSOR_HISTORY_READ.value,
            Permission.STATS_READ.value,
            Permission.SYSTEM_READ.value,
            Permission.SETTINGS_READ.value,
            Permission.LABEL_TEMPLATES_READ.value,
            Permission.LABEL_DEVICES_READ.value,
            Permission.WEBSOCKET_CONNECT.value,
        ],
        "is_system": True,
    },
}

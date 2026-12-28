"""Notification template model for customizable notification messages."""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base


class NotificationTemplate(Base):
    """Model for notification message templates."""

    __tablename__ = "notification_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    event_type: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    title_template: Mapped[str] = mapped_column(Text, nullable=False)
    body_template: Mapped[str] = mapped_column(Text, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


# Default templates for seeding
DEFAULT_TEMPLATES = [
    {
        "event_type": "print_start",
        "name": "Print Started",
        "title_template": "Print Started",
        "body_template": "{printer}: {filename}\nEstimated: {estimated_time}",
    },
    {
        "event_type": "print_complete",
        "name": "Print Completed",
        "title_template": "Print Completed",
        "body_template": "{printer}: {filename}\nTime: {duration}\nFilament: {filament_grams}g",
    },
    {
        "event_type": "print_failed",
        "name": "Print Failed",
        "title_template": "Print Failed",
        "body_template": "{printer}: {filename}\nTime: {duration}\nReason: {reason}",
    },
    {
        "event_type": "print_stopped",
        "name": "Print Stopped",
        "title_template": "Print Stopped",
        "body_template": "{printer}: {filename}\nTime: {duration}",
    },
    {
        "event_type": "print_paused",
        "name": "Print Paused",
        "title_template": "Print Paused",
        "body_template": "{printer}: {filename}\nReason: {reason}",
    },
    {
        "event_type": "print_resumed",
        "name": "Print Resumed",
        "title_template": "Print Resumed",
        "body_template": "{printer}: {filename}\nPaused for: {paused_for}",
    },
    {
        "event_type": "print_progress",
        "name": "Print Progress",
        "title_template": "Print {progress}% Complete",
        "body_template": "{printer}: {filename}\nRemaining: {remaining_time}",
    },
    {
        "event_type": "print_missing_spool_assignment",
        "name": "Missing Spool Assignment",
        "title_template": "Missing Spool Assignment",
        "body_template": "{printer}: print started with missing spool assignments\nSlots: {missing_slots}\nExpected profile:\n{missing_slot_details}",
    },
    {
        # Sent on the print_missing_spool_assignment EVENT (same toggle and
        # subscription) when a finished print could not charge a tray it drew
        # from — its own wording, because the event's template says the print
        # STARTED without an assignment (audit D4).
        "event_type": "print_usage_not_recorded",
        "name": "Filament Not Charged",
        "title_template": "Filament not charged",
        "body_template": "{printer}: the print finished, but this filament reached no spool – the slot had no spool assigned by the end\n{missing_slot_details}",
    },
    {
        # The same EVENT again: a finished print's slot named a Spoolman spool that is
        # another spool (or gone) in Spoolman now — not charged, and the binding removed
        # (spec spoolman-binding-identity §8).
        "event_type": "print_usage_spool_changed",
        "name": "Spool Changed in Spoolman",
        "title_template": "Filament not charged: spool changed",
        "body_template": "{printer}: the print finished, but this filament was not charged – the Spoolman spool its slot was assigned to is another spool in Spoolman now, or was deleted there. The slot's assignment was removed; assign the slot again.\n{missing_slot_details}",
    },
    {
        "event_type": "printer_offline",
        "name": "Printer Offline",
        "title_template": "Printer Offline",
        "body_template": "{printer} has disconnected",
    },
    {
        "event_type": "printer_error",
        "name": "Printer Error",
        "title_template": "Printer Error: {error_type}",
        "body_template": "{printer}\n{error_detail}",
    },
    {
        "event_type": "ai_failure_detection",
        "name": "AI Failure Detection",
        "title_template": "Possible Print Failure Detected",
        "body_template": (
            "{printer}: {task_name}\nProvider: {provider}\nPrint quality: {print_quality}\n"
            "Confidence: {confidence}\nAction taken: {action}"
        ),
    },
    {
        "event_type": "plate_not_empty",
        "name": "Plate Not Empty",
        "title_template": "Plate Not Empty - Print Paused",
        "body_template": "{printer}: Objects detected on build plate. Print has been paused. Clear plate and resume.",
    },
    {
        # A swap printer's plate changer used its last plate (upstream #3575).
        "event_type": "plate_changer_empty",
        "name": "Plate Changer Empty",
        "title_template": "Plate Changer Empty",
        "body_template": (
            "{printer}: all {capacity} plates used. Refill the plate changer and empty its bin, then reset the count "
            "on the printer card. The queue sends this printer nothing until then."
        ),
    },
    {
        "event_type": "filament_deficit",
        "name": "Filament Will Run Out",
        "title_template": "Filament Will Run Out",
        "body_template": (
            "{printer}: {print_name} needs {needed}g in slot {slot}, which holds {available}g "
            "– short by {missing}g. The print has started anyway."
        ),
    },
    {
        "event_type": "filament_low",
        "name": "Filament Low",
        "title_template": "Filament Low",
        "body_template": "{printer}: Slot {slot} at {remaining_percent}%",
    },
    {
        "event_type": "maintenance_due",
        "name": "Maintenance Due",
        "title_template": "Maintenance Due",
        "body_template": "{printer}:\n{items}",
    },
    {
        "event_type": "ams_humidity_high",
        "name": "AMS Humidity High",
        "title_template": "AMS Humidity Alert",
        "body_template": "{printer} {ams_label}: Humidity {humidity}% exceeds {threshold}% threshold",
    },
    {
        "event_type": "ams_drying_suspended",
        "name": "AMS Auto-Drying Suspended",
        "title_template": "Auto-drying stopped",
        "body_template": (
            "{printer} {ams_label}: {cycles} drying cycles in a row ended at {humidity}%, still above the "
            "{threshold}% threshold. An AMS reads higher while warm, so this threshold cannot be reached "
            "here. Automatic drying is paused for this unit until the reading comes down."
        ),
    },
    {
        # The same switch as ``ams_drying_suspended`` (upstream #3478): the unit
        # never heated, so the advice is the timer and the power, not the threshold.
        "event_type": "ams_drying_not_heating",
        "name": "AMS Auto-Drying Not Heating",
        "title_template": "Auto-drying stopped",
        "body_template": (
            "{printer} {ams_label}: stopped automatic drying. The printer accepted {cycles} drying commands in "
            "a row, but each time the drying timer stood still and the unit did not heat. Clear the timer with "
            "Stop Drying on the printer card and check the AMS power; automatic drying resumes once humidity "
            "is back at or below {threshold}%."
        ),
    },
    {
        # A cycle that ran to term, whoever started it (upstream #3714).
        "event_type": "ams_drying_complete",
        "name": "AMS Drying Complete",
        "title_template": "AMS Drying Complete",
        "body_template": "{printer} {ams_label}: drying complete (duration: {duration} h, temperature: {temperature}°C)",
    },
    {
        "event_type": "scheduled_drying_started",
        "name": "Scheduled Drying Started",
        "title_template": "Drying started",
        "body_template": "{printer} {ams_label}: scheduled drying started – {filament}, {temp}°C for {hours} h. {schedule}",
    },
    {
        "event_type": "scheduled_drying_completed",
        "name": "Scheduled Drying Finished",
        "title_template": "Drying finished",
        "body_template": "{printer} {ams_label}: scheduled drying finished ({hours} h at {temp}°C). {schedule}",
    },
    {
        "event_type": "scheduled_drying_failed",
        "name": "Scheduled Drying Failed",
        "title_template": "Drying did not happen",
        "body_template": "{printer} {ams_label}: scheduled drying did not happen – {reason}. {schedule}",
    },
    {
        "event_type": "ams_temperature_high",
        "name": "AMS Temperature High",
        "title_template": "AMS Temperature Alert",
        "body_template": "{printer} {ams_label}: Temperature {temperature}°C exceeds {threshold}°C threshold",
    },
    {
        "event_type": "bed_cooled",
        "name": "Bed Cooled",
        "title_template": "Bed Cooled",
        "body_template": "{printer}: Bed cooled to {bed_temp}°C (threshold: {threshold}°C)",
    },
    {
        "event_type": "first_layer_complete",
        "name": "First Layer Complete",
        "title_template": "First Layer Complete",
        "body_template": "{printer}: {filename}\nLayer 1/{total_layers} done",
    },
    {
        "event_type": "pause_coming_up",
        "name": "Pause Coming Up",
        "title_template": "Pause Coming Up",
        "body_template": "{printer}: {filename}\nPause at layer {layer}/{total_layers}, {time_to_pause}",
    },
    {
        "event_type": "print_outcome_unchecked",
        "name": "Print Result Not Checked",
        "title_template": "Print Result Not Checked",
        "body_template": (
            "{printer}: {filename}\nFinished {finished_at}. Nobody has checked the result yet.\n{archive_url}"
        ),
    },
    {
        "event_type": "test",
        "name": "Test Notification",
        "title_template": "BamDude Test",
        "body_template": "This is a test notification. If you see this, notifications are working!",
    },
    # Queue notifications
    {
        "event_type": "queue_job_added",
        "name": "Queue Job Added",
        "title_template": "Job Queued",
        "body_template": "{job_name} added to queue for {target}",
    },
    {
        "event_type": "queue_job_started",
        "name": "Queue Job Started",
        "title_template": "Queue Job Started",
        "body_template": "{printer}: {job_name}\nEstimated: {estimated_time}",
    },
    {
        "event_type": "queue_job_waiting",
        "name": "Queue needs attention",
        "title_template": "Some queued jobs need attention",
        "body_template": "{job_name} · {target_model}\n{waiting_reason}",
    },
    {
        # A queued job waits for a filament the inventory has none of (upstream #3590, G02 N16).
        "event_type": "filament_out_of_stock",
        "name": "Filament Out of Stock",
        "title_template": "Filament Out of Stock",
        "body_template": "{job_name} · {target_model}\nWaits for {filament} – none left in inventory",
    },
    {
        "event_type": "queue_job_skipped",
        "name": "Queue Job Skipped",
        "title_template": "Job Skipped",
        "body_template": "{printer}: {job_name}\nReason: {reason}",
    },
    {
        "event_type": "queue_job_failed",
        "name": "Queue Job Failed",
        "title_template": "Job Failed to Start",
        "body_template": "{printer}: {job_name}\nReason: {reason}",
    },
    {
        "event_type": "queue_completed",
        "name": "Queue Completed",
        "title_template": "Queue Complete",
        "body_template": "All {completed_count} queued jobs have finished",
    },
    {
        "event_type": "printer_queue_completed",
        "name": "Printer Queue Completed",
        "title_template": "Queue Complete",
        "body_template": "{printer}: queue finished – all jobs done",
    },
    {
        "event_type": "user_created",
        "name": "Welcome Email",
        "title_template": "Welcome to {app_name}",
        "body_template": "Welcome {username}!\n\nYour account has been created. Your sign-in details are added securely below.",
    },
    {
        "event_type": "password_reset",
        "name": "Password Reset",
        "title_template": "{app_name} - Password Reset",
        "body_template": "Hello {username},\n\nYour password has been reset. Your new sign-in details are added securely below.",
    },
    # Self-service recovery. Carries a one-time LINK, never a password: the
    # account is not touched until somebody proves they read the message.
    # ``password_reset`` above stays for the admin-initiated reset, which does
    # still set a password and mail it.
    {
        "event_type": "password_reset_link",
        "name": "Password Reset Link",
        "title_template": "{app_name} - Reset your password",
        "body_template": (
            "Hello {username},\n\n"
            "Somebody asked to reset the password for your {app_name} account. "
            "Use the protected reset link at the end of this email to choose a new password.\n\n"
            "The link works once and stops working after {ttl_hours} hour(s).\n\n"
            "If this was not you, ignore this message - your password has not been changed."
        ),
    },
    # Inventory stock-forecasting alerts (upstream #1184). Scaffold only —
    # no backend trigger fires these today; ForecastPanel renders alerts
    # client-side. Templates exist so a future scheduled aggregator (or a
    # contributor) can wire them without a schema change.
    {
        "event_type": "stock_reorder_alert",
        "name": "Stock Reorder Alert",
        "title_template": "Reorder Alert: {filament}",
        "body_template": "{filament} ({brand}) has reached the reorder point.\nStock: {stock_g}g | Rate: {rate_g_day}g/day | Days left: {days_left}d\nReorder now to avoid a stock break.",
    },
    {
        "event_type": "spare_parts_low",
        "name": "Spare Part Below Minimum",
        "title_template": "Spare part below minimum",
        "body_template": "{item}: {remaining} {unit} left, minimum {min}",
    },
    {
        "event_type": "stock_break_alert",
        "name": "Stock Break Alert",
        "title_template": "Stock Break Risk: {filament}",
        "body_template": "{filament} ({brand}) will run out before replenishment arrives.\nStock: {stock_g}g | Rate: {rate_g_day}g/day | Lead time: {lead_time_days}d\nOnly {days_left}d of stock remaining – order immediately.",
    },
    # The stock-break subscription's text for a SKU whose every spool is
    # archived and that no other brand covers (2026-11-20): it ran out. Sent
    # once, under the stock_break_alert event — a template, not an event.
    {
        "event_type": "stock_depleted_alert",
        "name": "Stock Ran Out",
        "title_template": "Out of stock: {filament}",
        "body_template": "{filament} ({brand}) ran out: its last spool was archived, and no spool of this material and colour is on the shelf under another brand.\nRate while it lasted: {rate_g_day}g/day | Lead time: {lead_time_days}d\nOrder it if the colour is still needed; otherwise turn off alerts for this SKU in the forecast.",
    },
    # Another program's message (spec external-app-messages-spec). The sender is added by the code, never
    # by this template, so editing it cannot make an app's message pass for BamDude's own.
    {
        "event_type": "external_app_message",
        "name": "Message From an External App",
        "title_template": "{level_icon} {title}",
        "body_template": "{message}\n{link}",
    },
    # What became of a PrintArmy take (spec drukarmy-progress §5); the words are in ``notify_ui.drukarmy``.
    {
        "event_type": "drukarmy_take",
        "name": "PrintArmy Request",
        "title_template": "PrintArmy: {headline}",
        "body_template": "Request {request} · {order}\n{what}\n{url}",
    },
    # User email notification templates (sent to the print job owner)
    {
        "event_type": "user_print_start",
        "name": "User Print Started Email",
        "title_template": "Your Print Has Started",
        "body_template": "Hello {username},\n\nYour print job has started on {printer}.\n\nFile: {filename}\n\nYou will be notified when it completes.",
    },
    {
        "event_type": "user_print_complete",
        "name": "User Print Completed Email",
        "title_template": "Your Print Is Complete",
        "body_template": "Hello {username},\n\nYour print job has completed on {printer}.\n\nFile: {filename}",
    },
    {
        "event_type": "user_print_failed",
        "name": "User Print Failed Email",
        "title_template": "Your Print Has Failed",
        "body_template": "Hello {username},\n\nYour print job has failed on {printer}.\n\nFile: {filename}",
    },
    {
        "event_type": "user_print_stopped",
        "name": "User Print Stopped Email",
        "title_template": "Your Print Has Been Stopped",
        "body_template": "Hello {username},\n\nYour print job was stopped on {printer}.\n\nFile: {filename}",
    },
    {
        "event_type": "sensor_above_max",
        "name": "Sensor Above Limit",
        "title_template": "Sensor Alert",
        "body_template": "{location} – {quantity} {value} {unit}, above {limit}",
    },
    {
        "event_type": "sensor_below_min",
        "name": "Sensor Below Limit",
        "title_template": "Sensor Alert",
        "body_template": "{location} – {quantity} {value} {unit}, below {limit}",
    },
    {
        "event_type": "sensor_back_in_range",
        "name": "Sensor Back In Range",
        "title_template": "Sensor Recovered",
        "body_template": "{location} – {quantity} {value} {unit}, back in range",
    },
    {
        "event_type": "sensor_silent",
        "name": "Sensor Silent",
        "title_template": "Sensor Silent",
        "body_template": "{location} – {sensor} has not reported for {minutes} min",
    },
    {
        "event_type": "sensor_speaking_again",
        "name": "Sensor Reporting Again",
        "title_template": "Sensor Recovered",
        "body_template": "{location} – {sensor} is reporting again",
    },
    {
        "event_type": "ha_sensor_alert",
        "name": "Printer HA Sensor Alert",
        "title_template": "Printer Sensor Alert",
        "body_template": "{printer}: {sensor} reports {state}",
    },
    {
        "event_type": "location_ha_sensor_alert",
        "name": "Storage HA Sensor Alert",
        "title_template": "Storage Sensor Alert",
        "body_template": "{location}: {sensor} reports {state}",
    },
    {
        "event_type": "plug_meter_stalled",
        "name": "Plug Energy Counter Stalled",
        "title_template": "Plug Energy Counter Stalled",
        "body_template": (
            "The energy counter of plug {plug} has not changed since {since}, although its power history "
            "shows a load. Print energy may be estimated or unknown. Check where the plug's total comes "
            "from. If the device has hung, unplug it from the mains and plug it back in once prints have "
            "finished; the relay button does not restart its electronics."
        ),
    },
]

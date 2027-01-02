from bdh_sdk import PluginSpec, Setting, SettingsPage, Tile
from bdh_sdk.plugins import INT, LIFECYCLE_ALWAYS, NETWORK_NONE

spec = PluginSpec(
    id="device_control",
    app="device_control",
    urls="device_control.urls",
    status="device_control.homepage.status",
    shortcuts="device_control.homepage.shortcuts",
    run_shortcut="device_control.homepage.run_shortcut",
    # The assistant can list and activate scenes, list and move the blinds, list and switch the
    # lights (incl. the garage's) and the deck heaters and exhaust fans; not the TV/Sonos power.
    tools="device_control.assistant.tools",
    run_tool="device_control.assistant.run_tool",
    tiles=(
        Tile(
            title="Controls",
            url_name="device_control",
            icon="device_control/hub/icon.svg",
            section="lodge",
            subtitle="Lights, shades, scenes & more",
            order=10,
        ),
    ),
    settings=(
        Setting(
            "scenes_filter",
            "Scenes to show",
            help="Comma-separated Home Assistant scene names for the Scenes tab "
                 "and homepage shortcuts. Empty shows every scene.",
        ),
        Setting(
            "heater_auto_off_minutes",
            "Deck heaters auto-off",
            type=INT,
            default=120,
            minimum=0,
            maximum=720,
            unit="min",
            help="When a guest turns the deck heaters on, from the screen or with the assistant, "
                 "turn them off again after this many minutes. 0 leaves them on.",
        ),
    ),
    # The floor plan editor (admins only).
    settings_pages=(
        SettingsPage("Floor plan", "device_control_plan_settings",
                     subtitle="Draw the home and place its lights and shades",
                     icon="fas fa-map"),
    ),
    api_version=2,
    # Lights/switches/shades tabs and scenes.
    permissions=(
        "ha.read:switch.*",
        "ha.read:light.*",
        "ha.read:cover.*",
        "ha.read:fan.*",
        "ha.read:scene.*",
        "ha.call:switch.turn_on",
        "ha.call:switch.turn_off",
        "ha.call:switch.toggle",
        "ha.call:light.turn_on",
        "ha.call:light.turn_off",
        "ha.call:light.toggle",
        "ha.call:cover.open_cover",
        "ha.call:cover.close_cover",
        "ha.call:cover.stop_cover",
        "ha.call:cover.set_cover_position",
        "ha.call:scene.turn_on",
        # No ha.call:fan.*: the hub's scoped service table has no fan
        # services yet, so native fan.* devices show "needs permission"
        # (plan_views.writable). Fans on switch.* work.
        # TVs tab, admins only: turn a TV's "Internet via USA" on or off. The hub
        # holds the UniFi key and the route; every change needs an admin's
        # action ticket (#82).
        "unifi.route:tvs_via_usa",
    ),
    # Home Assistant is reached through the hub broker; nothing else is needed.
    network=NETWORK_NONE,
    # Keeps the homepage lights status live (on_demand would let it go
    # hours stale while the app sleeps), and the worker turns guest-on deck
    # heaters off on time.
    lifecycle=LIFECYCLE_ALWAYS,
    memory_mb=96,
)


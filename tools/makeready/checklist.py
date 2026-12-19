"""Make-Ready Inspection checklist: the D&S Turn Standard.

Goal: anyone who walks a unit produces the same scope of work. So every item
carries three things written once, here:

  label  what to check
  hint   how to check it, in plain English, so a newer staff member knows
         what "good" looks like
  fix    the scope-of-work line printed when the item is flagged. The
         inspector adds quantity, a note and photos; they never write the task.

plus the trade that bids it. Items that must exist in every unit (detectors,
keys, door stops, window coverings) are generated per location from the setup
answers, so a missing one becomes "Install smoke detector: Level 2" instead of
depending on someone noticing.

STANDARD holds the lines that go on every scope of work whether anything is
flagged or not (rekey confirmation, deep clean, filters, detector testing...).

To change the standard: edit this file. Item keys are built from the section id
and the label text, so reordering or adding items never scrambles a saved
inspection; renaming a label orphans only that one item's answer.
"""
import re

# --------------------------------------------------------------------------
# Trades (scope of work can be grouped by these for bidding)
# --------------------------------------------------------------------------
CLEAN = "Cleaning"
PAINT = "Paint & Drywall"
PLUMB = "Plumbing"
ELEC = "Electrical"
HVAC = "HVAC"
APPL = "Appliances"
FLOOR = "Flooring"
LOCKS = "Doors, Locks & Keys"
WIN = "Windows & Blinds"
HANDY = "Handyman"
PEST = "Pest & Odor"
EXT = "Exterior & Grounds"
TRADES = [CLEAN, PAINT, PLUMB, ELEC, HVAC, APPL, FLOOR, LOCKS, WIN, HANDY, PEST, EXT]


# --------------------------------------------------------------------------
# Setup questions
# --------------------------------------------------------------------------
PROFILE = [
    {"key": "bedrooms",  "label": "Bedrooms",  "type": "count", "min": 0, "max": 8, "default": 3},
    {"key": "bathrooms", "label": "Bathrooms (count half baths)", "type": "count", "min": 1, "max": 6, "default": 2},
    {"key": "levels",    "label": "Finished levels (count a finished basement)", "type": "count", "min": 1, "max": 4, "default": 1},
    {"key": "back_door",     "label": "Back or side exterior door", "type": "bool", "default": True},
    {"key": "dining",        "label": "Separate dining room",       "type": "bool", "default": False},
    {"key": "den",           "label": "Den / bonus room",           "type": "bool", "default": False},
    {"key": "fireplace",     "label": "Fireplace",                  "type": "bool", "default": False},
    {"key": "sliding_doors", "label": "Sliding glass door",         "type": "bool", "default": False},
    {"key": "fridge",        "label": "Refrigerator provided",      "type": "bool", "default": True},
    {"key": "dishwasher",    "label": "Dishwasher",                 "type": "bool", "default": True},
    {"key": "disposal",      "label": "Garbage disposal",           "type": "bool", "default": False},
    {"key": "laundry",       "label": "Washer / dryer hookups",     "type": "bool", "default": True},
    {"key": "carpet",        "label": "Carpet anywhere in the unit", "type": "bool", "default": True},
    {"key": "central_hvac",  "label": "Central heat / air (has a filter)", "type": "bool", "default": True},
    {"key": "garage",        "label": "Garage",                     "type": "bool", "default": False},
    {"key": "garage_cars",   "label": "Garage size (cars)",         "type": "count", "min": 1, "max": 4, "default": 1, "dep": "garage"},
    {"key": "garage_doors",  "label": "Garage overhead doors",      "type": "count", "min": 1, "max": 3, "default": 1, "dep": "garage"},
    {"key": "basement",      "label": "Unfinished basement",        "type": "bool", "default": False},
    {"key": "crawlspace",    "label": "Crawlspace",                 "type": "bool", "default": True},
    {"key": "utility",       "label": "Outside utility / storage room", "type": "bool", "default": False},
    {"key": "patio",         "label": "Patio, porch or deck",       "type": "bool", "default": True},
    {"key": "shed",          "label": "Shed / outbuilding",         "type": "bool", "default": False},
    {"key": "fence",         "label": "Fence and gates",            "type": "bool", "default": False},
    {"key": "paint_on_file", "label": "Exact wall paint (color + sheen) on file", "type": "bool", "default": False},
]
PROFILE_DEFAULTS = {p["key"]: p["default"] for p in PROFILE}


def I(label, hint, fix, trade=None, when=None, covers=None):
    return {"label": label, "hint": hint, "fix": fix, "trade": trade, "when": when, "covers": covers}


# --------------------------------------------------------------------------
# Reusable blocks
# --------------------------------------------------------------------------
def _room_basics(trade_default=HANDY, windows=True, stop=True, fan=True):
    """What every finished room gets checked for. fan=False for bathrooms (their exhaust fan has its own item)."""
    out = [
        I("Lights & fixtures all work, globes present",
          "Flip every switch, including closet lights. Every bulb lit, every globe there and not cracked.",
          "Repair/replace non-working light fixture or missing globe; replace burned-out bulbs to match the room.", ELEC),
    ] + ([
        I("Ceiling fan runs all speeds without wobbling",
          "If there's a fan: pull every chain or use the wall control. No wobble, no noise, light kit works. N/A if no fan.",
          "Repair or replace ceiling fan (balance, switch, light kit) so it runs all speeds quietly.", ELEC),
    ] if fan else []) + [
        I("Every outlet & switch works and has a cover plate",
          "Plug a tester or phone charger into each outlet and flip every switch. Every outlet and switch needs an uncracked cover. Count how many need work.",
          "Replace missing/cracked cover plates and repair non-working outlets or switches.", ELEC),
        I("Walls: nails, screws & anchors removed, holes patched",
          "Scan every wall. Anything hanging, any anchor, any hole bigger than a pin gets flagged.",
          "Remove all nails/screws/anchors; patch, sand flush and prime.", PAINT),
        I("Walls & ceiling paint clean, no stains or scuffs",
          "Look for scuffs, crayon, water stains on the ceiling, and patches that don't blend.",
          "{paint}", PAINT),
        I("No water stains on ceiling or under windows",
          "Brown rings on the ceiling or bubbling under a window sill mean a leak. Photo it even if it's old.",
          "Investigate source of water staining and repair; then seal stain and paint.", PLUMB),
        I("Flooring sound: no damage, lifting, gaps or soft spots",
          "Walk the whole floor. Look for gouges, lifting planks, pet stains and soft spots.",
          "Repair or replace damaged flooring.", FLOOR),
        I("Baseboards & trim attached and undamaged",
          "Kicked-in baseboard, missing quarter round and chewed corners are common.",
          "Reattach/replace damaged baseboard and trim, caulk and paint.", HANDY),
    ]
    if windows:
        out += [
            I("Every window has a working blind or curtain rod",
              "Count the windows. Raise and lower each blind. Bent slats, missing wands, broken cords or no covering at all get flagged.",
              "Install new 1\" vinyl mini blind (or curtain rod) on each window missing a working covering.", WIN),
            I("Every window opens, stays open, and latches",
              "Open each one all the way. It should slide without forcing, stay up on its own, and the latch should lock.",
              "Repair windows that stick, won't stay open, or won't latch (balances, sash locks).", WIN),
            I("Window screens (where there are screens) not torn or bent",
              "Screens aren't required, but any that are there can't be torn, loose or bent. N/A if no screens.",
              "Re-screen or replace torn/bent window screens.", WIN),
            I("Window glass intact, no fogged double panes",
              "Cracked panes or cloudy glass between panes (broken seal).",
              "Replace cracked or fogged glass.", WIN),
        ]
    if stop:
        out.append(I("Room door operates, latches and has a door stop",
                     "Open and close it. No rubbing, latches without shoving, and a stop so the knob can't hit the wall. Privacy locks release.",
                     "Adjust/repair door so it operates and latches; install door stop.", HANDY))
    return out


def _closet():
    return [
        I("Closet door works (bi-fold / slider on track)",
          "Bi-folds and sliders stay on their track and close fully. N/A if no closet.",
          "Repair or replace closet door and hardware so it runs on track and closes.", HANDY),
        I("Closet rod & shelf secure and level",
          "Push up on the rod, press on the shelf. Nothing pulls loose.",
          "Re-secure or replace closet rod/shelf.", HANDY),
    ]


def _ext_door(name):
    return [
        I("Door operates, latches, and has a door stop",
          "Open and close it. No rubbing, latches without shoving, stop present.",
          "Adjust/repair exterior door so it operates and latches; install door stop.", LOCKS),
        I("Lock is Kwikset SmartKey and was rekeyed on site",
          "D&S rule: every turn gets rekeyed. If it's SmartKey, rekey it now and mark OK. If it's not SmartKey, flag it.",
          "Replace knob and deadbolt with Kwikset SmartKey set, keyed alike to the other exterior doors.", LOCKS),
        I("Deadbolt throws fully with the door closed",
          "Turn it with the door shut. The bolt should go all the way into the frame without forcing.",
          "Adjust strike plate/door so deadbolt throws fully.", LOCKS),
        I("Working key for this door, tested in the lock",
          "At least one key that works this door (knob and deadbolt). Copies for tenants get cut at move-in.",
          "Cut and test a working key for this door.", LOCKS),
        I("Weatherstripping & door sweep seal (no daylight)",
          "Close the door and look for daylight around the edges and under it.",
          "Replace weatherstripping and/or door sweep.", LOCKS),
        I("Door & frame paint/finish both sides",
          "Peeling, kick marks, bare wood, rot at the bottom of the frame.",
          "Scrape, repair and paint exterior door and frame (both sides).", PAINT),
    ]


# --------------------------------------------------------------------------
# Sections. overview=True means a wide photo of the area is required.
# per_level=True repeats every item once per finished level ({level} in label).
# --------------------------------------------------------------------------
SECTIONS = [
    # ---------------- WHOLE UNIT ----------------
    # Big-picture calls. Flagging one covers the matching room-by-room items, so the
    # scope says "repaint the whole interior" once instead of room after room.
    {"id": "whole", "zone": "Interior", "name": "Whole Unit (big-picture calls)", "overview": False, "items": [
        I("Whole interior needs paint (not room by room)",
          "Walk the unit once before you start. If most rooms need paint, flag this: every room's paint and patch items are covered by it. Note any ceilings, trim or doors to include, and colors.",
          "Repaint entire interior: patch all holes, then paint all walls corner to corner (ceilings, trim and doors as noted). Record the color and sheen used.",
          PAINT, covers=["Walls & ceiling paint", "Walls: nails, screws & anchors"]),
        I("Replace all blinds so they match (not just damaged ones)",
          "Only when the blinds are mismatched or worn throughout. Otherwise leave this OK and flag damaged blinds room by room.",
          "Replace every window blind in the unit with matching 1\" vinyl mini blinds (count in quantity).",
          WIN, covers=["Every window has a working blind"]),
        I("Flooring needs replacing throughout (type and rooms in the note)",
          "Only when flooring is being replaced unit-wide. Note the flooring type and which rooms.",
          "Replace flooring throughout (type and rooms per note).",
          FLOOR, covers=["Flooring sound"]),
        I("Whole exterior needs paint",
          "Peeling or faded paint on most of the siding and trim.",
          "Prep and repaint exterior siding and trim (scrape, prime bare wood, caulk).", PAINT),
    ]},

    # ---------------- INTERIOR ----------------
    {"id": "front_door", "zone": "Interior", "name": "Front Door", "overview": True,
     "items": _ext_door("Front Door") + [
         I("Working mailbox key (if the unit has a locking mailbox)",
           "Test it in the mailbox. N/A if there's no locking mailbox.",
           "Obtain a working mailbox key or replace the mailbox lock.", LOCKS),
     ]},

    {"id": "back_door", "zone": "Interior", "name": "Back / Side Door", "when": "back_door", "overview": True,
     "items": _ext_door("Back Door")},

    {"id": "living", "zone": "Interior", "name": "Living Room", "overview": True, "items": _room_basics()},

    {"id": "slider", "zone": "Interior", "name": "Sliding Glass Door", "when": "sliding_doors", "overview": False, "items": [
        I("Rolls smoothly end to end", "Slide it with one hand. Sticking or grinding means the rollers are shot.",
          "Replace/adjust slider rollers and clean track so door rolls smoothly.", WIN),
        I("Latch locks and security bar present", "Latch catches without lifting; bar or pin in the track.",
          "Repair slider latch; supply security bar.", LOCKS),
        I("Screen door present and rolls", "Screen on its track, no tears.", "Repair or replace slider screen door.", WIN),
        I("Blind or curtain rod on the slider", "Vertical blind or rod present and working.",
          "Install vertical blind or curtain rod on sliding door.", WIN),
    ]},

    {"id": "fireplace", "zone": "Interior", "name": "Fireplace", "when": "fireplace", "overview": False, "items": [
        I("Damper opens, closes and holds", "Work it open and closed with a flashlight.", "Repair fireplace damper.", HANDY),
        I("Firebox clean, screen/doors present", "Ash removed, screen or glass doors present and working.",
          "Clean firebox; repair or replace screen/doors.", CLEAN),
        I("Surround & mantel clean, no cracks", "Soot, cracks, loose brick or tile.", "Clean and repair fireplace surround.", HANDY),
    ]},

    {"id": "dining", "zone": "Interior", "name": "Dining Room", "when": "dining", "overview": True, "items": _room_basics()},
    {"id": "den", "zone": "Interior", "name": "Den / Bonus Room", "when": "den", "overview": True, "items": _room_basics() + _closet()},

    {"id": "kitchen", "zone": "Interior", "name": "Kitchen", "overview": True,
     "items": _room_basics(stop=False) + [
         I("Cabinet doors & drawers open, close, align; all pulls present",
           "Open every door and drawer. Hinges tight, pulls all there, drawers slide.",
           "Adjust/repair cabinet doors, hinges, drawer slides; replace missing pulls to match.", HANDY),
         I("Cabinet paint & finish in good shape",
           "Chips, worn spots around the pulls, stains, peeling or mismatched touch-ups. Needs attention means the cabinets get touched up or repainted: say which in the note.",
           "Touch up or repaint kitchen cabinets (which ones and how in the note; match the existing color).", PAINT),
         I("Cabinet shelves & sink base solid, no water damage",
           "Press on each shelf. Check the sink base floor for swelling or soft spots.",
           "Repair/replace water-damaged sink base or broken shelves.", HANDY),
         I("Countertop GFCI outlets trip and reset",
           "Press TEST then RESET on each counter GFCI. If it won't trip or reset, flag it.",
           "Replace kitchen GFCI outlet(s).", ELEC),
         I("Countertop undamaged; caulk at backsplash intact",
           "Burns, deep cuts, lifting laminate, open seams; caulk line along the backsplash.",
           "Repair countertop damage and re-caulk backsplash.", HANDY),
     ]},

    {"id": "range", "zone": "Interior", "name": "Kitchen: Range & Vent Hood", "overview": False, "items": [
        I("All burners work", "Turn each one on. Gas lights evenly, electric glows.", "Repair/replace non-working burner(s) or igniter.", APPL),
        I("Oven heats (set to 350 at the start of the walk)", "Should be hot when you get here.", "Repair oven so it heats (element/igniter/thermostat).", APPL),
        I("Vent hood / microwave: fan all speeds & light work", "Run every speed, turn the light on, check the filter.",
          "Repair vent hood/microwave; replace grease filter.", APPL),
        I("Racks, knobs, drip pans present and not rusted", "Right number of racks, every knob there.",
          "Replace missing/rusted oven racks, knobs or drip pans.", APPL),
    ]},

    {"id": "fridge", "zone": "Interior", "name": "Kitchen: Refrigerator", "when": "fridge", "overview": False, "items": [
        I("Fridge and freezer cold", "Freezer actually frozen, fridge cold, not just humming.", "Repair refrigerator so both compartments hold temperature.", APPL),
        I("Door gaskets seal, shelves & bins intact", "Close a dollar bill in the door; it should drag when pulled out.",
          "Replace torn gaskets and missing/broken shelves or bins.", APPL),
        I("Icemaker / water dispenser works (N/A if none)", "Dispense water and look for ice.", "Repair icemaker/water dispenser.", APPL),
    ]},

    {"id": "dishwasher", "zone": "Interior", "name": "Kitchen: Dishwasher", "when": "dishwasher", "overview": False, "items": [
        I("Runs a full cycle and drains (start it early)", "Should fill, wash and drain with no standing water at the end.",
          "Repair dishwasher so it completes a cycle and drains.", APPL),
        I("No leaks at door or underneath", "Feel the floor in front and look under the toe kick.", "Repair dishwasher leak.", APPL),
        I("Racks, wheels and spray arm intact", "Pull both racks out. Missing wheels and rusted tines are common.",
          "Replace dishwasher racks/wheels/spray arm.", APPL),
        I("Secured to the counter", "Pull the door down. The unit shouldn't tip forward.", "Secure dishwasher mounting brackets.", APPL),
    ]},

    {"id": "kitchen_plumb", "zone": "Interior", "name": "Kitchen: Sink & Plumbing", "overview": False, "items": [
        I("Faucet: hot & cold work, no drips, good flow", "Run both, then shut off. Watch the spout and the base. Weak flow = clogged aerator.",
          "Repair/replace kitchen faucet or cartridge; clean aerator.", PLUMB),
        I("Fill test: sink 25-50% full drains quickly with no leaks underneath",
          "Stopper in, fill each bowl 25-50% full, pull the stopper. Watch it drain, and while it drains check under the sink with a flashlight and a dry paper towel on every joint.",
          "Repair leak under kitchen sink and/or clear slow drain.", PLUMB),
        I("Strainers & stopper present", "Basket strainers in each bowl, stopper holds water.", "Replace sink strainers/stopper.", PLUMB),
        I("Sink caulk intact", "Bead around the rim: cracked, moldy or missing?", "Remove old caulk and re-caulk sink.", PLUMB),
        I("Disposal runs without humming or grinding",
          "Run water, flip the switch. Humming without spinning means jammed. Never put a hand in it.",
          "Repair or replace garbage disposal.", PLUMB, "disposal"),
        I("Disposal splash guard present, no leaks underneath", "Rubber baffle not torn; dry underneath while it runs.",
          "Replace disposal splash guard / repair disposal leak.", PLUMB, "disposal"),
    ]},

    {"id": "bath", "zone": "Interior", "name": "Bathroom", "repeat": "bathrooms", "overview": True,
     "items": _room_basics(stop=False, fan=False) + [
         I("Toilet flushes, refills and stops (no running)", "Flush it and listen. Running or slow refill means flapper or fill valve.",
           "Replace toilet flapper and/or fill valve.", PLUMB),
         I("Toilet anchored: no rocking or looseness", "Grab the bowl and rock it side to side and front to back. Any movement means loose bolts or a bad wax ring, and possible floor rot.",
           "Pull toilet, replace wax ring and closet bolts, reset; check subfloor.", PLUMB),
         I("Toilet seat & lid present, tight, not cracked", "Seat shouldn't slide.", "Replace toilet seat.", PLUMB),
         I("Sink faucet: hot & cold work, no drips; stopper works", "Run both, then shut off and watch for drips.", "Repair bath faucet/stopper.", PLUMB),
         I("Fill test: sink 25-50% full drains quickly with no leaks underneath",
           "Stopper in, fill 25-50%, pull the stopper. Watch it drain and check the trap and supply lines underneath with a flashlight and a dry paper towel.",
           "Repair leak under bathroom sink and/or clear slow drain.", PLUMB),
         I("Tub/shower: hot & cold, drains quickly, no drips", "Run it 1-2 minutes. Hot within a minute; no standing water; no drip after shut-off.",
           "Repair tub/shower valve, drain or drip.", PLUMB),
         I("Shower head & diverter work", "Even spray, diverter sends all water up.", "Replace shower head/diverter.", PLUMB),
         I("Shower/tub controls: no leak behind the handle; trim plate sealed",
           "With the water running, look and feel around the handle and trim plate. Water seeping out, a handle that keeps dripping after it's off, or a loose plate with no caulk = flag.",
           "Repair leaking tub/shower valve (cartridge or stems) and reseal the trim plate.", PLUMB),
         I("Tub/shower caulk & grout intact (no mold)", "Moldy or split caulk is replaced, never covered over. Missing grout lets water in the wall.",
           "Remove old caulk and re-caulk tub/shower; regrout missing grout.", PLUMB),
         I("Exhaust fan works and pulls air", "Turn it on and hold a tissue to the grille. It should hold.", "Repair/replace bath exhaust fan.", ELEC),
         I("GFCI outlet trips and resets", "Press TEST then RESET. Safety item: if it won't trip, flag it.", "Replace GFCI outlet.", ELEC),
         I("Vanity cabinet & drawers work, no water damage", "Doors close, base floor not swollen.", "Repair vanity cabinet/water damage.", HANDY),
         I("Mirror / medicine cabinet intact", "Cracked or de-silvered (black creeping in at edges)?", "Replace mirror/medicine cabinet.", HANDY),
         I("Towel bar, TP holder & shower rod secure", "Tug each one. Shower rod has both end caps.", "Re-anchor or replace towel bar, TP holder or shower rod.", HANDY),
         I("Door operates, privacy lock works, door stop present", "Lock and release; can still open from outside in an emergency.",
           "Repair bath door/privacy lock; install door stop.", HANDY),
     ]},

    {"id": "bed", "zone": "Interior", "name": "Bedroom", "repeat": "bedrooms", "overview": True,
     "items": _room_basics() + _closet() + [
         I("Smoke detector in this bedroom, works, with fresh batteries",
           "Every bedroom needs its own. Put in fresh batteries now (log them in Supplies used), then press test. Missing, or won't sound with new batteries = flag.",
           "Install/replace smoke detector in this bedroom.", ELEC),
     ]},

    {"id": "halls", "zone": "Interior", "name": "Hallways, Stairs & Closets", "overview": True,
     "items": _room_basics(windows=False, stop=False) + [
         I("Handrail secure on any stair with more than 3 risers (N/A if none)",
           "Grab it and pull. No wobble. Any stair with more than 3 risers needs a rail, inside or out.",
           "Install or re-secure stair handrail.", HANDY),
         I("Every hall, linen & pantry door works and has a stop",
           "The doors not covered in a room section. Open and close each one.",
           "Repair hall/linen/pantry doors; install door stops.", HANDY),
         I("Attic access panel in place", "Hatch closed and seated.", "Reinstall/repair attic access panel.", HANDY),
     ]},

    {"id": "laundry", "zone": "Interior", "name": "Laundry", "when": "laundry", "overview": True, "items": [
        I("Washer valves turn and don't drip; drain box intact", "Turn each valve a little; look for drips and corrosion.",
          "Replace washer supply valves / repair drain box.", PLUMB),
        I("Dryer vent connected and vents outside", "Duct connected at the wall, not crushed; flap opens outside when running.",
          "Repair dryer vent duct so it vents outside.", HVAC),
        I("Dryer outlet / gas line capped and safe", "Outlet cover on; gas stub capped if no dryer.", "Repair dryer outlet or cap gas line.", ELEC),
        I("Laundry GFCI / outlet works", "Test it.", "Repair laundry outlet / GFCI.", ELEC),
        I("Shelf secure; door or bi-fold works", "Shelf anchored; door runs on its track.", "Re-secure shelf / repair laundry door.", HANDY),
    ]},

    {"id": "safety", "zone": "Interior", "name": "Smoke & CO Detectors (every floor)", "per_level": True, "overview": False, "items": [
        I("Smoke detector on {level}, works, with fresh batteries",
          "Every floor needs one in addition to the bedrooms (the one in the hall outside the bedrooms counts). A smoke/CO combo counts for both. Put in fresh batteries now (log them in Supplies used), then press test.",
          "Install/replace smoke detector on {level}.", ELEC),
        I("CO detector on {level}, works, with fresh batteries",
          "D&S rule: a CO detector on every floor. A smoke/CO combo counts. Fresh batteries, then press test.",
          "Install/replace CO detector on {level} (a smoke/CO combo is fine).", ELEC),
    ]},

    {"id": "systems", "zone": "Interior", "name": "Electrical Panel, Extinguisher & Leaks", "overview": False, "items": [
        I("Fire extinguisher in the kitchen, gauge in the green", "Mounted or under the sink, needle in the green, pin in.",
          "Supply new fire extinguisher (kitchen).", HANDY),
        I("Electrical panel: cover on, every open breaker slot blanked off", "Open the panel door only. Any open slot or missing knockout gets flagged.",
          "Install blank fillers in all open breaker slots.", ELEC),
        I("Every plumbing fixture run; no active leaks or drips anywhere",
          "Run every faucet, tub, shower and toilet in the unit. Then with everything off, look for drips and check the ceilings under bathrooms.",
          "Locate and repair active leak/drip (location in note).", PLUMB),
        I("Hidden leak test: meter leak indicator still with all fixtures off",
          "Shut every faucet and make sure toilets aren't running. Watch the meter's small triangle/dial for 2 minutes. Any movement = hidden leak.",
          "Locate and repair hidden water leak (meter moving with all fixtures off).", PLUMB),
    ]},

    {"id": "hvac", "zone": "Interior", "name": "Heating & Cooling", "when": "central_hvac", "overview": False, "items": [
        I("Filter(s) replaced with the right size", "Pull each one. Dirty or the wrong size = flag. Enter every filter's size and location above.",
          "Replace HVAC filter(s) (sizes and locations recorded).", HVAC),
        I("Heat runs and blows warm", "Set to heat; vents warm within a few minutes.", "Service heating system; not producing heat.", HVAC),
        I("A/C cools: supply air 15-20°F colder than return",
          "Run cool 10+ minutes. Thermometer at a supply vent vs the return grille. Less than 15° difference = flag.",
          "Service A/C; temperature split under 15°F.", HVAC),
        I("Thermostat secure, readable, responds", "Screen works, buttons respond, mounted tight.", "Replace thermostat.", HVAC),
        I("Condensate pan dry, drain line clear", "Look under the air handler. Water or rust in the pan = flag.", "Clear condensate drain line; clean/replace pan.", HVAC),
        I("Every register & return has its grille", "None missing, none painted shut.", "Replace missing/damaged registers and return grilles.", HVAC),
        I("Outdoor unit clear, panels on, line insulation intact", "No vines or leaves packed in; insulation on the copper lines.",
          "Clean condenser; replace line-set insulation/panels.", HVAC),
    ]},

    {"id": "water_heater", "zone": "Interior", "name": "Water Heater", "overview": True, "items": [
        I("No leaks at connections or base; no rust streaks", "Top connections, base, and the floor around it.", "Repair water heater leak / evaluate for replacement.", PLUMB),
        I("Makes hot water: hot within a minute at the nearest tap", "Run the closest faucet on hot.", "Repair water heater so it heats.", PLUMB),
        I("Drain pan present (if indoors above finished space)", "N/A in a garage or basement on slab.", "Install water heater drain pan.", PLUMB),
    ]},

    {"id": "carpet", "zone": "Interior", "name": "Carpet", "when": "carpet", "overview": False, "items": [
        I("Carpet can be cleaned (not replaced)",
          "Your call. Flag it if stains, pet damage, burns or wear mean it needs replacing. Note which rooms.",
          "Replace carpet and pad in the rooms noted.", FLOOR),
        I("Seams down, no exposed tack strip at thresholds", "Exposed tack strip is a safety issue.", "Re-stretch/repair carpet seams and thresholds.", FLOOR),
    ]},

    {"id": "odor", "zone": "Interior", "name": "Odor & Pests", "overview": False, "items": [
        I("No pet or smoke odor", "Walk in from outside and smell. Pet urine or smoke = flag.", "Odor treatment (ozone/enzyme) and seal affected surfaces.", PEST),
        I("No signs of fleas, roaches, rodents or wood-destroying insects",
          "Droppings in cabinets, roach casings, flea bites at the ankles, mud tubes in the crawlspace.",
          "Pest control treatment for the pest noted (only when there are signs).", PEST),
    ]},

    # ---------------- EXTERIOR ----------------
    {"id": "garage", "zone": "Exterior", "name": "Garage", "when": "garage", "overview": True, "items": [
        I("Overhead door #{n} opens and closes smoothly", "Run it full travel. No binding, scraping or loud grinding.",
          "Service/repair garage overhead door #{n}.", HANDY, "per_garage_door"),
        I("Overhead door #{n} auto-reverses (safety test)", "Lay a 2x4 flat under the door and close it. It must reverse when it touches. Also break the photo-eye beam.",
          "Adjust/repair garage door #{n} auto-reverse and photo eyes.", HANDY, "per_garage_door"),

        I("1 working remote per car space ({cars} total)", "Test each remote on every door it should open. A 1-car garage needs 1 remote, a 2-car needs 2.",
          "Supply/program garage remotes so there is 1 per car space ({cars} total).", LOCKS),
        I("Garage keypad works (N/A if none); code reset", "Reset the code and record it in the office file.",
          "Repair/replace garage keypad.", LOCKS),
        I("CO detector in the garage, works, with fresh batteries", "D&S rule. Fresh batteries, then press test.", "Install CO detector in garage.", ELEC),
        I("Garage entry door: latches, self-closes if it has a closer, keyed alike", "Door into the house. Test the lock and keys.",
          "Repair garage entry door; rekey to match.", LOCKS),
        I("GFCI outlets work", "Test and reset.", "Replace garage GFCI.", ELEC),
        I("Swept, empty, no oil stains or trash", "Nothing left behind.", "Clean out and sweep garage; degrease floor.", CLEAN),
    ]},

    {"id": "basement", "zone": "Exterior", "name": "Basement", "when": "basement", "overview": True, "items": [
        I("Dry: no water, efflorescence or musty smell", "White crust on walls or a damp smell = flag.", "Investigate and correct basement moisture.", EXT),
        I("Lights work; stairs and handrail solid", "Every bulb, every tread.", "Repair basement lights/stairs/handrail.", HANDY),
        I("Empty and swept", "Nothing left behind.", "Clean out and sweep basement.", CLEAN),
    ]},

    {"id": "utility", "zone": "Exterior", "name": "Outside Utility / Storage Room", "when": "utility", "overview": True, "items": [
        I("Door operates, latches and locks", "Open, close, lock.", "Repair utility room door/lock.", LOCKS),
        I("Empty, swept, no leaks", "Nothing left behind; dry floor.", "Clean out utility room; repair leak.", CLEAN),
    ]},

    {"id": "patio", "zone": "Exterior", "name": "Patio, Porch & Deck", "when": "patio", "overview": True, "items": [
        I("Lights work, globes present", "Flip the switch.", "Repair exterior light/globe.", ELEC),
        I("Railings solid, no rot", "Push on each rail; poke suspect spots.", "Repair/replace rotted or loose railing.", EXT),
        I("Boards and steps sound, no popped nails", "Walk it all. Springy boards and popped nails get flagged.", "Replace damaged decking/steps; set or replace popped fasteners.", EXT),
        I("Clean, no mildew or peeling", "Mildew, peeling paint, bare wood.", "Pressure wash and paint/stain deck or porch.", EXT),
    ]},

    {"id": "exterior", "zone": "Exterior", "name": "Building Exterior", "overview": True, "items": [
        I("Roof from the ground: no popped, lifted or missing shingles, punctures, heavy moss, limbs or debris buildup",
          "Walk all 4 sides and look up at every roof face, including porch and garage roofs. Flag popped nails or lifted, curled or missing shingles; holes or punctures; heavy moss; large limbs on the roof; piles of leaves or debris in the valleys and behind the chimney; sagging lines. Take a photo of anything you flag and note which side of the house.",
          "Roof repair: remove limbs and debris, clear moss, replace popped/missing/damaged shingles and repair punctures (sides noted).", EXT),
        I("Gutters clean; downspouts drain away from the foundation", "Plants growing out, overflow streaks, extensions missing.",
          "Clean gutters; install/repair downspout extensions.", EXT),
        I("Siding, trim, soffit & fascia sound, no rot or holes", "Loose boards, holes, flaking paint, wasp nests.", "Repair siding/trim/soffit/fascia; remove nests.", EXT),
        I("Windows & doors from outside: frames, sills & trim sound, no rot; caulk, glazing & paint intact",
          "Walk around and look at every window and exterior door from outside. Soft or rotted wood at sills, the bottom of sashes, door jambs and thresholds (press a screwdriver in; it shouldn't sink), missing glazing putty, gaps in the caulk around frames, peeling paint on trim. Note which windows and doors.",
          "Repair rotted window/door sills, sashes, jambs and trim; re-glaze and re-caulk; prime and paint (windows and doors noted).", WIN),
        I("All exterior lights work", "Front, back, flood and post lights.", "Repair exterior lighting.", ELEC),
        I("Exterior GFCI outlets work and have covers", "Test and reset; weatherproof covers close.", "Replace exterior GFCI/covers.", ELEC),
        I("Hose bibs work and don't drip", "Turn on and off.", "Repair/replace hose bib.", PLUMB),
        I("House numbers visible from the street", "Can a 911 driver read them at night?", "Install house numbers visible from the street.", EXT),
        I("Crawlspace dry, no odor, access door closes and latches", "Open the hatch and smell. Standing water or musty = flag.",
          "Correct crawlspace moisture; repair/secure crawlspace access door.", EXT, "crawlspace"),
        I("No rodent entry: foundation wall, vents and crawlspace door sealed",
          "Walk the foundation. Look for gaps in the wall, missing or broken vent screens, openings around and inside each vent, and gaps around the crawlspace door. Anything a pencil fits through lets a mouse in.",
          "Seal foundation openings for rodent exclusion (hardware cloth/vent screens/mortar/door gaps) at locations noted.", PEST, "crawlspace"),
    ]},

    {"id": "shed", "zone": "Exterior", "name": "Shed / Outbuilding", "when": "shed", "overview": True, "items": [
        I("Door operates and latches/locks", "No dragging; latch or lock holds.", "Repair shed door/latch.", HANDY),
        I("Shed roof: no missing or damaged shingles/panels, punctures, heavy moss or debris", "Look at the roof from the ground and the ceiling from inside for daylight or water stains.",
          "Repair shed roof; clear moss and debris.", EXT),
        I("Walls sound; empty", "No rot or holes; nothing left inside.", "Repair shed walls; clean out contents.", EXT),
    ]},

    {"id": "grounds", "zone": "Exterior", "name": "Grounds", "overview": True, "items": [
        I("Lawn cut and edged", "Cut, edged, trimmed at the street.", "Cut, edge and trim lawn.", EXT),
        I("Beds weeded, shrubs off siding, fresh mulch", "Shrubs cut back from siding and windows.", "Weed beds, prune shrubs, fresh mulch.", EXT),
        I("No dead trees or limbs over the house or driveway", "Look up.", "Remove dead tree/limbs.", EXT),
        I("Driveway & walks: no trip hazards; clean", "Heaved slabs, big cracks, oil stains.", "Repair trip hazards; pressure wash drive/walks.", EXT),
        I("Mailbox solid and closes", "Post straight, door closes.", "Repair/replace mailbox or post.", EXT),
        I("Fence & gates intact; gates latch", "Walk the line.", "Repair fence/gate.", EXT, "fence"),
        I("No trash, debris or belongings anywhere", "Behind the shed, under the deck, along the fence.", "Haul away trash, debris and belongings.", EXT),
    ]},
]

# --------------------------------------------------------------------------
# Unit data captured during the walk (goes into Rentvine on Complete, like the RentCheck new-property data).
#   appliance: photo of the data plate -> brand / model / serial read from it (editable), fuel if listed.
#              "type" is the Rentvine appliance type. Every appliance can be marked "None in this unit".
#   filters:   up to MAX_FILTERS rows of size + location (Rentvine Filter 1-4 Size / Location).
#   text:      one answer (+ optional photo), e.g. the water shutoff location.
# --------------------------------------------------------------------------
MAX_FILTERS = 4
FUELS = ["Gas", "Electric"]


def A(aid, name, rv_type, fuel=None, when=None):
    return {"kind": "appliance", "id": aid, "name": name, "type": rv_type, "fuel": fuel, "when": when}


DATA = {
    "range": [A("range", "Range / stove", "Stove", FUELS),
              A("microwave", "Over-the-range microwave", "Microwave")],
    "fridge": [A("fridge", "Refrigerator", "Refrigerator")],
    "dishwasher": [A("dishwasher", "Dishwasher", "Dishwasher")],
    "kitchen_plumb": [A("disposal", "Garbage disposal", "Garbage Disposal", when="disposal")],
    "laundry": [A("washer", "Washer", "Washer"), A("dryer", "Dryer", "Dryer", FUELS)],
    "hvac": [{"kind": "filters", "id": "filters", "name": "HVAC filters", "max": MAX_FILTERS},
             A("hvac_in", "Furnace / air handler (inside unit)", "Furnace", ["Gas", "Electric", "Heat pump"]),
             A("hvac_out", "Outdoor A/C or heat pump unit", "Central Air Conditioning")],
    "water_heater": [A("water_heater", "Water heater", "Water Heater", FUELS)],
    "systems": [{"kind": "text", "id": "water_shutoff", "name": "Water shutoff location",
                 "placeholder": "e.g. crawlspace, left of the access door; or the valve beside the water heater",
                 "photo": True}],
}


def data_specs(sec_id, p):
    return [d for d in DATA.get(sec_id, []) if not d.get("when") or p.get(d["when"])]


def data_missing(spec, unit):
    """What's still needed for one data block (empty list = done). unit = state["unit"]."""
    unit = unit or {}
    # "Couldn't find it" (John, Dec 18 2026): the inspector can't always find the shutoff, a label or the filters.
    # Marking it lets the inspection complete; the report and the office email list it as not found.
    if spec["kind"] == "filters":
        if unit.get("filters_nf"):
            return []
        rows = [f for f in (unit.get("filters") or []) if (f.get("size") or "").strip() or (f.get("location") or "").strip()]
        if not rows:
            return ["HVAC filter size and location"]
        return ["Filter %d: %s" % (i + 1, "size" if not (f.get("size") or "").strip() else "location")
                for i, f in enumerate(rows) if not ((f.get("size") or "").strip() and (f.get("location") or "").strip())]
    if spec["kind"] == "text":
        t = unit.get(spec["id"]) or {}
        return [] if (t.get("v") or "").strip() or t.get("nf") else [spec["name"]]
    a = (unit.get("appl") or {}).get(spec["id"]) or {}
    if a.get("none") or a.get("nf"):
        return []
    out = []
    if not ((a.get("model") or "").strip() or a.get("noplate")):
        out.append("%s model number (photo the label, or tick none in unit / can't read it / couldn't find it)" % spec["name"])
    if spec.get("fuel") and not a.get("fuel"):
        out.append("%s: gas or electric" % spec["name"])
    return out


# Sections that are part of one room for the overview-photo rule (kitchen subs share the kitchen photo).

# --------------------------------------------------------------------------
# Every turn. contractor=True lines print on the Scope of Work (real work, every
# time). contractor=False lines are D&S's own tasks: they show in Follow-up only,
# so a contractor never prices boilerplate. Everything else is checked in the
# walk and only goes on the scope when it's flagged. (task, trade, when, contractor)
# --------------------------------------------------------------------------
STANDARD = [
    ("Deep clean entire unit to D&S move-in standard: inside all appliances, cabinets and drawers inside and out, "
     "baseboards, blinds, ceiling fans, light fixtures, window sills and tracks, outlet covers, doors and frames; "
     "descale tubs, showers, toilets and faucets; floors last.", CLEAN, None, True),
    ("Replace HVAC filter (record size and date on the filter).", HVAC, "central_hvac", True),
    ("Professional carpet cleaning (where carpet is not being replaced); provide the receipt.", FLOOR, "carpet_to_clean", True),
    ("Rekey every exterior lock (SmartKey rekeyed on site during the walk); confirm a working key for each keyed door.", LOCKS, None, False),
    ("Reset keypad lock and garage keypad codes; record the new codes in the office file.", LOCKS, None, False),
    ("Replace refrigerator water filter (if equipped).", APPL, "fridge", False),
]

PAINT_ON_FILE = ("Touch up with the exact paint on file (same color and sheen); if the touch-up flashes or looks "
                 "splotchy, repaint the wall corner to corner.")
PAINT_NO_MATCH = ("Repaint affected walls corner to corner (no exact paint on file; don't spot-touch from a "
                  "scraping match). Record the color and sheen used.")


def _slug(s):
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:48]


def _level_names(n):
    n = max(1, min(int(n or 1), 4))
    if n == 1:
        return ["Main level"]
    return ["Level %d" % k for k in range(1, n + 1)]


def _prof(profile):
    p = dict(PROFILE_DEFAULTS)
    p.update(profile or {})
    return p


def _expand_items(sec_id, items, p):
    out, seen = [], set()
    for it in items:
        when = it.get("when")
        reps = [None]
        if when == "per_garage_door":
            n = int(p.get("garage_doors") or 0)
            reps = list(range(1, n + 1))
        elif when and not p.get(when, PROFILE_DEFAULTS.get(when)):
            continue
        for r in reps:
            def sub(t, r=r):
                t = t.replace("{paint}", PAINT_ON_FILE if p.get("paint_on_file") else PAINT_NO_MATCH)
                t = t.replace("{cars}", str(p.get("garage_cars") or 1))
                return t.replace("{n}", str(r)) if r else t
            label = sub(it["label"])
            key = "%s:%s" % (sec_id, _slug(label))
            assert key not in seen, key
            seen.add(key)
            row = {"key": key, "label": label, "hint": it["hint"], "fix": sub(it["fix"]), "trade": it["trade"]}
            if it.get("covers"):
                row["covers"] = it["covers"]
            out.append(row)
    return out


def extra_areas(p):
    """Rooms the profile doesn't cover, added by name during the walk (sunroom, office, 2nd den...).
    Each gets the same checks as a finished room, plus a closet. Ids stay stable so answers survive a rebuild."""
    out, seen = [], set()
    for a in (p.get("extra_areas") or [])[:12]:
        if not isinstance(a, dict):
            continue
        aid = re.sub(r"[^a-z0-9]", "", str(a.get("id") or "").lower())[:12]
        name = re.sub(r"\s+", " ", str(a.get("name") or "")).strip()[:40]
        if not aid or not name or aid in seen:
            continue
        seen.add(aid)
        out.append((aid, name))
    return out


def _extra_areas(p):
    secs = []
    for aid, name in extra_areas(p):
        sid = "xa_" + aid
        secs.append({"zone": "Interior", "overview": True, "id": sid, "name": name,
                     "items": _expand_items(sid, _room_basics() + _closet(), p)})
    return secs


def room_nick(p, sid):
    """The inspector's name for a bedroom or bathroom ("front corner"), saved in profile["room_names"] (John, Dec 18 2026)."""
    v = ((p or {}).get("room_names") or {}).get(sid) if isinstance((p or {}).get("room_names"), dict) else ""
    return re.sub(r"\s+", " ", str(v or "")).strip().strip("()")[:40]


def with_nick(name, nick):
    """'Bedroom 3' + 'front corner' -> 'Bedroom 3 (front corner)'. Used everywhere the room is printed."""
    return "%s (%s)" % (name, nick) if nick else name


# Bump when the checklist or unit-data blocks change, so inspections started on an older list get the new
# checks and fields when they're opened or reopened (upgrade() below).
VERSION = 3


def upgrade(old_sections, profile=None, marks=None, custom=None):
    """Today's checklist for this profile, keeping what was already done on an older one (John, Dec 18 2026):
    every current section, item and unit-data block appears (answers carry over: keys don't change when the
    wording doesn't); an old item that's no longer on the list stays only if it was flagged, and an old area
    that no longer exists stays only if it holds a flagged item or an added item, so nothing on the scope is lost."""
    new = build(profile)
    marks, custom = marks or {}, custom or {}
    flagged = lambda it: (marks.get(it.get("key")) or {}).get("s") == "flag"
    olds = {s_.get("id"): s_ for s_ in old_sections or [] if isinstance(s_, dict)}
    ids = set()
    for s_ in new:
        ids.add(s_["id"])
        o = olds.get(s_["id"])
        if o:
            have = {i["key"] for i in s_["items"]}
            s_["items"] = s_["items"] + [dict(i) for i in o.get("items") or [] if i.get("key") not in have and flagged(i)]
    for sid, o in olds.items():
        if sid in ids:
            continue
        keep = [dict(i) for i in o.get("items") or [] if flagged(i)]
        if keep or custom.get(sid):
            new.append(dict(o, items=keep, data=[], overview=False, v=VERSION))
    return new


def build(profile=None):
    """Return the concrete ordered section list for one property."""
    p = _prof(profile)
    out = []
    for sec in SECTIONS:
        if sec["id"] == "kitchen":
            out += _extra_areas(p)       # rooms added during the walk sit with the other living spaces
        when = sec.get("when")
        if when and not p.get(when):
            continue
        base = {"zone": sec["zone"], "overview": bool(sec.get("overview")), "data": data_specs(sec["id"], p)}
        if sec.get("per_level"):
            items = []
            for lvl in _level_names(p.get("levels")):
                lv = [dict(it, label=it["label"].replace("{level}", lvl), fix=it["fix"].replace("{level}", lvl))
                      for it in sec["items"]]
                items += lv
            out.append(dict(base, id=sec["id"], name=sec["name"], items=_expand_items(sec["id"], items, p)))
            continue
        rep = sec.get("repeat")
        if rep:
            n = max(0, min(int(p.get(rep, 1) or 0), 8))
            for k in range(1, n + 1):
                sid = "%s%d" % (sec["id"], k)
                nm = "%s %d" % (sec["name"], k) if n > 1 else sec["name"]
                out.append(dict(base, id=sid, base=nm, nick=room_nick(p, sid), name=with_nick(nm, room_nick(p, sid)),
                                items=_expand_items(sid, sec["items"], p)))
        else:
            out.append(dict(base, id=sec["id"], name=sec["name"], items=_expand_items(sec["id"], sec["items"], p)))
    out = [s for s in out if s["items"]]
    for s in out:
        s["v"] = VERSION
    # Link room items to the whole-unit call that covers them.
    for s in out:
        for w in s["items"]:
            for prefix in w.get("covers") or []:
                for s2 in out:
                    if s2 is s:
                        continue
                    for it in s2["items"]:
                        if it["label"].startswith(prefix):
                            it["coveredBy"] = w["key"]
                            it["coveredLabel"] = w["label"]
    return out


def _carpet_to_clean(p, marks):
    """Carpet cleaning only when there is carpet that stays: the setup says there's carpet,
    the walk didn't mark the carpet items N/A, and flooring isn't being replaced throughout."""
    if not p.get("carpet"):
        return False
    if marks is None:
        return True
    carpet = [m for k, m in marks.items() if k.startswith("carpet:")]
    if carpet and all((m or {}).get("s") == "na" for m in carpet):
        return False
    if (marks.get("whole:" + _slug("Flooring needs replacing throughout (type and rooms in the note)")) or {}).get("s") == "flag":
        return False
    return True


def standard_lines(profile=None, contractor=None, marks=None):
    """Every-turn lines for this property: [(task, trade, contractor)].
    contractor=True/False filters to the contractor lines or D&S's own tasks.
    marks (the walk's answers) lets a line drop out when the walk shows it doesn't apply."""
    p = _prof(profile)
    out = []
    for task, trade, when, is_con in STANDARD:
        if when == "carpet_to_clean":
            if not _carpet_to_clean(p, marks):
                continue
        elif when and not p.get(when):
            continue
        if contractor is not None and is_con != contractor:
            continue
        out.append((task, trade, is_con))
    return out


# Supplies the inspector installs or uses during the turn, logged with a count so the owner gets billed.
# "detail" is the placeholder for the size/type box. Order = order of the quick-add buttons.
SUPPLIES = [
    {"key": "smoke", "name": "Smoke detector", "detail": "e.g. 10-year sealed battery, Bedroom 2"},
    {"key": "co", "name": "CO detector", "detail": "e.g. plug-in, hallway"},
    {"key": "combo", "name": "Smoke/CO combo detector", "detail": "e.g. Level 2 hallway"},
    {"key": "extinguisher", "name": "Fire extinguisher", "detail": "e.g. 2.5 lb ABC, kitchen"},
    {"key": "bulbs", "name": "Light bulbs", "detail": "e.g. LED A19 60W"},
    {"key": "filter", "name": "HVAC filter", "detail": "size, e.g. 16x25x1"},
    {"key": "keys", "name": "Keys made", "detail": "e.g. front and back door"},
    {"key": "rekey", "name": "Locks rekeyed", "detail": "e.g. front, back, garage entry"},
    {"key": "batteries", "name": "Batteries", "detail": "e.g. 9V for detectors"},
    {"key": "other", "name": "Other", "detail": "what it is, size, where"},
]
SUPPLY_NAMES = {s["key"]: s["name"] for s in SUPPLIES}


def clean_supply(x):
    """One logged supply line from the browser -> safe stored form, or None."""
    if not isinstance(x, dict):
        return None
    sid = str(x.get("id") or "")
    if not sid or len(sid) > 40 or not all(c.isalnum() for c in sid):
        return None
    key = x.get("item") if x.get("item") in SUPPLY_NAMES else "other"
    name = str(x.get("name") or "").strip()[:60] if key == "other" else SUPPLY_NAMES[key]
    try:
        qty = int(float(x.get("qty") or 1))
    except (TypeError, ValueError):
        qty = 1
    return {"id": sid, "item": key, "name": name or "Other", "qty": max(1, min(qty, 999)),
            "detail": str(x.get("detail") or "").strip()[:80], "by": str(x.get("by") or "").strip()[:60],
            "deleted": bool(x.get("deleted"))}


def total_items(sections):
    return sum(len(s["items"]) for s in sections)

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

# Policy switches (John's calls; flip here, not in the code below)
FLEA_TREAT_EVERY_PET_TENANT = True   # pets in the last tenancy -> flea treatment goes on every scope

# --------------------------------------------------------------------------
# Setup questions
# --------------------------------------------------------------------------
PROFILE = [
    {"key": "bedrooms",  "label": "Bedrooms",  "type": "count", "min": 0, "max": 6, "default": 3},
    {"key": "bathrooms", "label": "Bathrooms (count half baths)", "type": "count", "min": 1, "max": 5, "default": 2},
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
    {"key": "garage",        "label": "Garage",                     "type": "bool", "default": False},
    {"key": "garage_doors",  "label": "Garage overhead doors",      "type": "count", "min": 0, "max": 3, "default": 1, "dep": "garage"},
    {"key": "basement",      "label": "Unfinished basement",        "type": "bool", "default": False},
    {"key": "crawlspace",    "label": "Crawlspace",                 "type": "bool", "default": True},
    {"key": "utility",       "label": "Outside utility / storage room", "type": "bool", "default": False},
    {"key": "patio",         "label": "Patio, porch or deck",       "type": "bool", "default": True},
    {"key": "shed",          "label": "Shed / outbuilding",         "type": "bool", "default": False},
    {"key": "fence",         "label": "Fence and gates",            "type": "bool", "default": False},
    {"key": "paint_on_file", "label": "Exact wall paint (color + sheen) on file", "type": "bool", "default": False},
    {"key": "pets_prior",    "label": "Last tenant had pets",       "type": "bool", "default": False},
]
PROFILE_DEFAULTS = {p["key"]: p["default"] for p in PROFILE}


def I(label, hint, fix, trade=None, when=None):
    return {"label": label, "hint": hint, "fix": fix, "trade": trade, "when": when}


# --------------------------------------------------------------------------
# Reusable blocks
# --------------------------------------------------------------------------
def _room_basics(trade_default=HANDY, windows=True, stop=True):
    """What every finished room gets checked for."""
    out = [
        I("Lights & fixtures all work, globes present",
          "Flip every switch, including closet lights. Every bulb lit, every globe there and not cracked.",
          "Repair/replace non-working light fixture or missing globe; replace burned-out bulbs to match the room.", ELEC),
        I("Ceiling fan runs all speeds without wobbling",
          "If there's a fan: pull every chain or use the wall control. No wobble, no noise, light kit works. N/A if no fan.",
          "Repair or replace ceiling fan (balance, switch, light kit) so it runs all speeds quietly.", ELEC),
        I("Every outlet & switch works and has a cover plate",
          "Plug a tester or phone charger into each outlet. Every outlet and switch needs an uncracked cover.",
          "Replace missing/cracked cover plates and repair non-working outlets or switches.", ELEC),
        I("Walls: nails, screws & anchors removed, holes patched",
          "Scan every wall. Anything hanging, any anchor, any hole bigger than a pin gets flagged.",
          "Remove all nails/screws/anchors; patch, sand flush and prime.", PAINT),
        I("Walls & ceiling paint clean, no stains or scuffs",
          "Look for scuffs, crayon, water stains on the ceiling, and patches that don't blend.",
          "Paint walls/ceiling per D&S paint rule (touch up only with exact paint on file; otherwise repaint wall corner to corner).", PAINT),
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
              "Install new 2\" vinyl mini blind (or curtain rod) on each window missing a working covering.", WIN),
            I("Every window opens, stays open, and locks",
              "Open each one all the way. It should stay up on its own and the latch should lock.",
              "Repair windows that stick, won't stay open, or won't lock (balances, sash locks).", WIN),
            I("Every window has a screen with no tears",
              "Screens on every operable window, no holes or bent frames.",
              "Replace/re-screen missing or torn window screens.", WIN),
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
        I("Keys: 2 for tenant + 2 for office, tested in this door",
          "Test every key you're handing over in this lock. Count them.",
          "Cut and test keys so there are 2 tenant + 2 office keys for this door.", LOCKS),
        I("Weatherstripping & door sweep seal (no daylight)",
          "Close the door and look for daylight around the edges and under it.",
          "Replace weatherstripping and/or door sweep.", LOCKS),
        I("Peephole present (front door)",
          "Solid front doors need a viewer. N/A for back doors or doors with glass.",
          "Install door viewer (peephole).", LOCKS),
        I("Door & frame paint/finish both sides",
          "Peeling, kick marks, bare wood, rot at the bottom of the frame.",
          "Scrape, repair and paint exterior door and frame (both sides).", PAINT),
    ]


# --------------------------------------------------------------------------
# Sections. overview=True means a wide photo of the area is required.
# per_level=True repeats every item once per finished level ({level} in label).
# --------------------------------------------------------------------------
SECTIONS = [
    # ---------------- INTERIOR ----------------
    {"id": "front_door", "zone": "Interior", "name": "Front Door", "overview": True,
     "items": _ext_door("Front Door") + [
         I("Mailbox key works (if the unit has a locking mailbox)",
           "Test it in the mailbox. N/A if there's no locking mailbox.",
           "Obtain/replace mailbox key or lock so 2 working keys are available.", LOCKS),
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
         I("Cabinet shelves & sink base solid, no water damage",
           "Press on each shelf. Check the sink base floor for swelling or soft spots.",
           "Repair/replace water-damaged sink base or broken shelves.", HANDY),
         I("Countertop undamaged; caulk at backsplash intact",
           "Burns, deep cuts, lifting laminate, open seams; caulk line along the backsplash.",
           "Repair countertop damage and re-caulk backsplash.", HANDY),
     ]},

    {"id": "range", "zone": "Interior", "name": "Kitchen: Range & Vent Hood", "overview": False, "items": [
        I("All burners work", "Turn each one on. Gas lights evenly, electric glows.", "Repair/replace non-working burner(s) or igniter.", APPL),
        I("Oven heats (set to 350 at the start of the walk)", "Should be hot when you get here.", "Repair oven so it heats (element/igniter/thermostat).", APPL),
        I("Anti-tip bracket installed", "Grab the back of the range and tip gently forward. It should catch. Tip-overs injure kids.",
          "Install range anti-tip bracket.", APPL),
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

    {"id": "disposal", "zone": "Interior", "name": "Kitchen: Disposal", "when": "disposal", "overview": False, "items": [
        I("Runs without humming or grinding", "Run water, flip the switch. Humming without spinning means jammed. Never put a hand in it.",
          "Repair or replace garbage disposal.", PLUMB),
        I("Splash guard present, no leaks underneath", "Rubber baffle not torn; dry underneath while running.",
          "Replace splash guard / repair disposal leak.", PLUMB),
    ]},

    {"id": "kitchen_plumb", "zone": "Interior", "name": "Kitchen: Sink & Plumbing", "overview": False, "items": [
        I("Faucet: hot & cold work, no drips, good flow", "Run both, then shut off. Watch the spout and the base. Weak flow = clogged aerator.",
          "Repair/replace kitchen faucet or cartridge; clean aerator.", PLUMB),
        I("No leaks under the sink (dry paper towel test)", "Run water for a minute, then wipe every joint and supply line with a dry paper towel.",
          "Repair leak under kitchen sink.", PLUMB),
        I("Sink drains quickly; strainers & stopper present", "Fill and drain. Basket strainers present.", "Clear slow drain; replace strainers/stopper.", PLUMB),
        I("Sink caulk intact", "Bead around the rim: cracked, moldy or missing?", "Remove old caulk and re-caulk sink.", PLUMB),
    ]},

    {"id": "bath", "zone": "Interior", "name": "Bathroom", "repeat": "bathrooms", "overview": True,
     "items": _room_basics(stop=False) + [
         I("Toilet flushes, refills and stops (no running)", "Flush it and listen. Running or slow refill means flapper or fill valve.",
           "Replace toilet flapper and/or fill valve.", PLUMB),
         I("Toilet solid on the floor (no rocking)", "Grab the bowl and rock it. Movement means a bad wax ring and possible floor rot.",
           "Pull toilet, replace wax ring and closet bolts, reset; check subfloor.", PLUMB),
         I("Toilet seat & lid present, tight, not cracked", "Seat shouldn't slide.", "Replace toilet seat.", PLUMB),
         I("Sink: hot & cold, no drips, drains, stopper works", "Run both, fill and drain.", "Repair bath faucet/drain/stopper.", PLUMB),
         I("No leaks under the sink (dry paper towel test)", "Run water, wipe the trap and supply lines with a dry paper towel.",
           "Repair leak under bathroom sink.", PLUMB),
         I("Tub/shower: hot & cold, drains, no drips", "Run it. Hot within a minute; no standing water after.",
           "Repair tub/shower valve, drain or drip.", PLUMB),
         I("Shower head & diverter work", "Even spray, diverter sends all water up.", "Replace shower head/diverter.", PLUMB),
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
         I("Smoke detector in this bedroom, tests and is under 10 years old",
           "Press test. Check the date on the back; over 10 years gets replaced. Missing = flag.",
           "Install/replace smoke detector (10-year sealed battery) in this bedroom.", ELEC),
     ]},

    {"id": "halls", "zone": "Interior", "name": "Hallways, Stairs & Closets", "overview": True,
     "items": _room_basics(windows=False, stop=False) + [
         I("Smoke detector in the hall outside the bedrooms",
           "Required outside each sleeping area. Test it and check the date.",
           "Install/replace smoke detector (10-year sealed battery) in hall outside bedrooms.", ELEC),
         I("Handrail secure on any stair with 4+ risers (N/A if no stairs)",
           "Grab it and pull. No wobble. Missing rail on 4 or more steps is a code issue.",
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

    {"id": "safety", "zone": "Interior", "name": "Smoke & CO Detectors (every level)", "per_level": True, "overview": False, "items": [
        I("Smoke detector on {level}, tests, under 10 years old",
          "Every level needs one (in addition to bedrooms). Press test, check the date on the back.",
          "Install/replace smoke detector (10-year sealed battery) on {level}.", ELEC),
        I("CO detector on {level}, tests, under 7 years old",
          "D&S rule: CO detector on every level. Press test, check the date.",
          "Install/replace CO detector on {level}.", ELEC),
    ]},

    {"id": "systems", "zone": "Interior", "name": "Electrical Panel, Extinguisher & Leaks", "overview": False, "items": [
        I("Fire extinguisher in the kitchen, gauge in the green", "Mounted or under the sink, needle in the green, pin in.",
          "Supply new fire extinguisher (kitchen).", HANDY),
        I("Electrical panel: cover on, no open slots, breakers labeled", "Open the door only. Any missing knockout or unlabeled breaker gets flagged.",
          "Install blank fillers in open panel slots; label breakers.", ELEC),
        I("Hidden leak test: meter leak indicator still with all fixtures off",
          "Shut every faucet and make sure toilets aren't running. Watch the meter's small triangle/dial for 2 minutes. Any movement = hidden leak.",
          "Locate and repair hidden water leak (meter moving with all fixtures off).", PLUMB),
    ]},

    {"id": "hvac", "zone": "Interior", "name": "Heating & Cooling", "overview": True, "items": [
        I("Filter replaced (write the size in the note)", "Pull it out. Dirty or wrong size = flag. Always note the size.",
          "Replace HVAC filter (size noted).", HVAC),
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
        I("Relief valve has a discharge pipe to within 6\" of the floor", "A pipe off the side valve running down. Missing = flag.",
          "Install T&P relief valve discharge pipe.", PLUMB),
        I("Set to 120°F; hot water within a minute at the nearest tap", "Scald risk above 120.", "Adjust water heater to 120°F / repair so it heats.", PLUMB),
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
          "Pest control treatment for the pest noted.", PEST),
    ]},

    # ---------------- EXTERIOR ----------------
    {"id": "garage", "zone": "Exterior", "name": "Garage", "when": "garage", "overview": True, "items": [
        I("Overhead door #{n} opens and closes smoothly", "Run it full travel. No binding, scraping or loud grinding.",
          "Service/repair garage overhead door #{n}.", HANDY, "per_garage_door"),
        I("Overhead door #{n} auto-reverses (safety test)", "Lay a 2x4 flat under the door and close it. It must reverse when it touches. Also break the photo-eye beam.",
          "Adjust/repair garage door #{n} auto-reverse and photo eyes.", HANDY, "per_garage_door"),
        I("2 working remotes for door #{n}; keypad code reset", "Test both remotes. Reset the keypad code and note it in the office file.",
          "Supply/program 2 garage remotes for door #{n}; reset keypad code.", LOCKS, "per_garage_door"),
        I("CO detector in the garage", "D&S rule. Test it and check the date.", "Install CO detector in garage.", ELEC),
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
        I("Roof: no missing, lifted or damaged shingles (from the ground)", "Look for missing tabs, sagging lines, debris.", "Roof repair: replace missing/damaged shingles.", EXT),
        I("Gutters clean; downspouts drain away from the foundation", "Plants growing out, overflow streaks, extensions missing.",
          "Clean gutters; install/repair downspout extensions.", EXT),
        I("Siding, trim, soffit & fascia sound, no rot or holes", "Loose boards, holes, flaking paint, wasp nests.", "Repair siding/trim/soffit/fascia; remove nests.", EXT),
        I("All exterior lights work", "Front, back, flood and post lights.", "Repair exterior lighting.", ELEC),
        I("Exterior GFCI outlets work and have covers", "Test and reset; weatherproof covers close.", "Replace exterior GFCI/covers.", ELEC),
        I("Hose bibs work and don't drip", "Turn on and off.", "Repair/replace hose bib.", PLUMB),
        I("House numbers visible from the street", "Can a 911 driver read them at night?", "Install house numbers visible from the street.", EXT),
        I("Crawlspace dry, no odor, vents & access door secure", "Open the hatch and smell. Standing water or musty = flag.",
          "Correct crawlspace moisture; secure vents and access door.", EXT, "crawlspace"),
    ]},

    {"id": "shed", "zone": "Exterior", "name": "Shed / Outbuilding", "when": "shed", "overview": True, "items": [
        I("Door operates and latches/locks", "No dragging; latch or lock holds.", "Repair shed door/latch.", HANDY),
        I("Roof and walls sound; empty", "No leaks, nothing left inside.", "Repair shed; clean out contents.", EXT),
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

# Sections that are part of one room for the overview-photo rule (kitchen subs share the kitchen photo).

# --------------------------------------------------------------------------
# On every scope of work, flagged or not. (task, trade, when)
# --------------------------------------------------------------------------
STANDARD = [
    ("Confirm every exterior lock is rekeyed (SmartKey rekeyed on site; non-SmartKey replaced per scope); "
     "2 tenant + 2 office keys per door.", LOCKS, None),
    ("Reset all keypad lock and garage keypad codes; record new codes in the office file.", LOCKS, None),
    ("Deep clean entire unit to D&S move-in standard: inside all appliances, cabinets and drawers inside and out, "
     "baseboards, blinds, ceiling fans, light fixtures, window sills and tracks, outlet covers, doors and frames; "
     "descale tubs, showers, toilets and faucets; floors last.", CLEAN, None),
    ("Replace HVAC filter (record size and date on the filter).", HVAC, None),
    ("Replace refrigerator water filter (if equipped).", APPL, "fridge"),
    ("Clean dryer vent duct from dryer connection to outside hood.", HVAC, "laundry"),
    ("Test every smoke and CO detector; replace any that fail or are past date (smoke 10 yrs, CO 7 yrs).", ELEC, None),
    ("Test every GFCI (kitchen, baths, laundry, garage, exterior).", ELEC, None),
    ("Replace all burned-out bulbs, matching color temperature within each room.", ELEC, None),
    ("Remove all nails, screws, anchors and hooks; patch, sand flush and prime every hole.", PAINT, None),
    ("PAINT_RULE", PAINT, None),
    ("Set water heater to 120°F.", PLUMB, None),
    ("Professional carpet cleaning (where carpet is not being replaced); keep the receipt.", FLOOR, "carpet"),
    ("Flea treatment (prior tenant had pets).", PEST, "pets_prior_flea"),
    ("Remove all trash and belongings, inside and out.", EXT, None),
    ("Cut, edge and trim lawn; weed beds.", EXT, None),
]

PAINT_ON_FILE = ("Touch up walls with the exact paint on file (same color and sheen). If touch-ups flash or look "
                 "splotchy, repaint the wall corner to corner.")
PAINT_NO_MATCH = ("No exact paint on file: repaint every patched wall corner to corner (do not spot-touch from a "
                  "scraping match). Record color and sheen used for the file.")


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
            sub = (lambda s: s.replace("{n}", str(r))) if r else (lambda s: s)
            label = sub(it["label"])
            key = "%s:%s" % (sec_id, _slug(label))
            assert key not in seen, key
            seen.add(key)
            out.append({"key": key, "label": label, "hint": it["hint"], "fix": sub(it["fix"]), "trade": it["trade"]})
    return out


def build(profile=None):
    """Return the concrete ordered section list for one property."""
    p = _prof(profile)
    out = []
    for sec in SECTIONS:
        when = sec.get("when")
        if when and not p.get(when):
            continue
        base = {"zone": sec["zone"], "overview": bool(sec.get("overview"))}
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
            n = max(0, min(int(p.get(rep, 1) or 0), 6))
            for k in range(1, n + 1):
                sid = "%s%d" % (sec["id"], k)
                out.append(dict(base, id=sid, name="%s %d" % (sec["name"], k) if n > 1 else sec["name"],
                                items=_expand_items(sid, sec["items"], p)))
        else:
            out.append(dict(base, id=sec["id"], name=sec["name"], items=_expand_items(sec["id"], sec["items"], p)))
    return [s for s in out if s["items"]]


def standard_lines(profile=None):
    """The lines that go on every scope of work for this property: [(task, trade)]."""
    p = _prof(profile)
    out = []
    for task, trade, when in STANDARD:
        if when == "pets_prior_flea":
            if not (FLEA_TREAT_EVERY_PET_TENANT and p.get("pets_prior")):
                continue
        elif when and not p.get(when):
            continue
        if task == "PAINT_RULE":
            task = PAINT_ON_FILE if p.get("paint_on_file") else PAINT_NO_MATCH
        out.append((task, trade))
    return out


def total_items(sections):
    return sum(len(s["items"]) for s in sections)

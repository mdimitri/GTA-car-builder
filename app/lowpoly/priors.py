"""Where cars usually have their parts: medians measured on hand-made layouts of 40 of the game's cars.

"belt" is a share of the car's height. Heights of bumpers, lamps, plates, grille and sill are shares of the belt height
(so that vans and off-roaders scale right); u values of front and rear parts are shares of the half width at that
height; everything else is in metres.
"""
PRIORS = {
    "belt": 0.677,                     # lower edge of the side windows
    "sill": 0.347,                     # lower end of a door line
    "pillar": 0.504,                   # place of the middle pillar between rear and front end of the side glass
    "glass_front_in": 0.105,           # side glass inside the cabin's front end (where the roof line is above the belt)
    "glass_rear_in": 0.301,            # ... and inside its rear end
    "glass_under_roof": 0.115,         # top of the side glass under the roof line
    "bumper_front": (0.289, 0.51),     # lower and upper edge
    "bumper_rear": (0.342, 0.566),
    "lamp_front": (0.593, 0.734, 0.484, 0.797),   # v low, v high, u inner, u outer
    "lamp_rear": (0.686, 0.9, 0.582, 0.872),
    "plate_front": (0.389, 0.49, 0.0, 0.287),
    "plate_rear": (0.661, 0.778, 0.0, 0.279),
    "grille": (0.582, 0.694, 0.0, 0.37),
    "screen_low": {"front": 0.02, "rear": 0.07},  # above the belt
    "screen_high": {"front": 0.098, "rear": 0.138},  # below the roof
    "screen_margin": 0.205,            # body half width minus glass half width at the same height
    "front_seam": 0.14,                # front door edge ahead of the front window
    "handle_down": 0.135,              # below the belt
    "handle_in": 0.135,                # ahead of the door's rear edge
    "mirror_x": 0.02,                  # from the front end of the front window
    "mirror_up": 0.0,                  # from the belt
    "exhaust_v": 0.42,
}

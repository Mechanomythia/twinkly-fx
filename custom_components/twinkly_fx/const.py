"""Constants for Twinkly FX."""

DOMAIN = "twinkly_fx"

RT_PORT = 7777
FPS = 25

SERVICE_PLAY = "play"
SERVICE_DIAL = "dial"
SERVICE_STOP = "stop"
SERVICE_UPLOAD_MOVIE = "upload_movie"

ATTR_EFFECT = "effect"
ATTR_DURATION = "duration"
ATTR_ONLY_IF_ON = "only_if_on"
ATTR_POSITION = "position"
ATTR_HOLD = "hold"
ATTR_PALETTE = "palette"
ATTR_LINGER = "linger"

DEFAULT_DURATION = 8.0
DEFAULT_HOLD = 4.0
DEFAULT_LINGER = 300.0   # s the tree stays live after the last input

MOVIE_NAME = "Warm twinkle"   # name of the uploaded movie (Gen2); see effects.MOVIES
MOVIE_FADE = 1.2              # s, crossfade into our own movie
BLACK_FADE = 0.6              # s, fade to black before another mode
FADE_IN = 1.0                 # s, brightness fade-in of that other mode
FADE_IN_STEPS = 10
WATCH_INTERVAL = 1.5          # s, token/mode check while streaming

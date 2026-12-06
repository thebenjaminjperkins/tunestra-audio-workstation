"""RMS matching for the paired signals sent to the listening output."""
from math import expm1, isfinite, sqrt

import numpy as np


class LevelMatcher:
    def __init__(self):
        self.reset()

    def reset(self):
        self.original_power = self.processed_power = 0.0
        self.active = False

    def apply(self, original, processed, listen_original, rate):
        signal = original if listen_original else processed
        with np.errstate(over="ignore"):
            dry_power = float(np.mean(np.square(original)))
            wet_power = float(np.mean(np.square(processed)))
        if not (isfinite(dry_power) and isfinite(wet_power)):
            return signal
        # Hold the last estimate in silence, including when either arm is effectively silent.
        if min(dry_power, wet_power) > 1e-8:
            weight = -expm1(-len(original) / (rate * 0.65)) if self.active else 1.0
            self.original_power += weight * (dry_power - self.original_power)
            self.processed_power += weight * (wet_power - self.processed_power)
            self.active = True
        return self.matched_signal(signal, listen_original)

    def matched_signal(self, signal, listen_original):
        if not self.active:
            return signal
        power = self.original_power if listen_original else self.processed_power
        quieter_power = min(self.original_power, self.processed_power)
        if power == quieter_power:
            return signal
        matched = signal * sqrt(quieter_power / power)
        matched.setflags(write=False)
        return matched

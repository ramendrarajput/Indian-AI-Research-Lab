"""Security classification for BRAHMA Memory Records."""
from enum import Enum


class MemoryClassification(str, Enum):
    INTERNAL = "INTERNAL"
    CONFIDENTIAL = "CONFIDENTIAL"
    RESTRICTED = "RESTRICTED"

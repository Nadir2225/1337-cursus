from enum import Enum


class Language(Enum):
    PYTHON = 1
    TEXT = 2


class Chunk:
    def __init__(self, first_index: int, last_index: int, content: str):
        self.first_index = first_index
        self.last_index = last_index
        self.content = content
import logging
import re
from functools import lru_cache

import jieba

from backend.document.crud import chunks

jieba.setLogLevel(logging.ERROR)


def tokens(s):
    return [w for w in jieba.lcut(s, HMM=False) if re.search(r"\w", w)]


@lru_cache(maxsize=256)
def terms(key):
    result = []
    for r in chunks[key]:
        words = tokens(r["search"])
        if r["original"].startswith("节点 | 环节"):
            phase = r["original"].split("\n")[1].split(" | ")[1]
            words.extend(["节点" + phase, r["location"].split("第")[0] + phase])
        words.append(r["chapter"].split()[0])
        result.append(words)
    return result


def initialize():
    jieba.initialize()

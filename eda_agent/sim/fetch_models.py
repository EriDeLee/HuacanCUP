"""下载不能放进仓库的 SPICE 模型到 models/（git 忽略），review-queue D26、D42。

    python tasks.py models

现在只有一个：LM393。仓库里原来那份取自 github.com/semianalog/mod12003
（那个仓库标的是 CC0，但这个文件是 1990 年 PARTS 4.03 生成的 National Semiconductor / TI
宏模型，CC0 仓库的作者不是它的权利人，文件里也没有许可文字）。
TI 官网现在的 LM393 PSpice 模型（slcj016b.zip，里面实际是 LM2903B 的模型）受 TI 的
「Important notice and disclaimer」约束：只许为使用 TI 产品的设计而用，「其他复制和展示一律禁止」。
两种都不能确认可以再分发，所以从仓库里拿掉，改成每台机器自己下载：钉死提交和 SHA-256，
下载的内容和原来仓库里那份的模型部分逐字相同，再在后面接上本仓库自己写的 LM393_DUAL。

只用标准库（urllib），不经 eda_agent/tools（那是给外部程序的；这里没有起子进程）。
"""

from __future__ import annotations

import hashlib
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from eda_agent.config import REPO_ROOT

MODELS_DIR = REPO_ROOT / "models"


@dataclass(frozen=True)
class Download:
    name: str  # models/ 下的文件名
    url: str
    sha256: str  # 下载内容的哈希（原样字节）
    header: str  # 写在文件最前面的说明
    footer: str = ""  # 接在后面的本仓库内容


LM393_HEADER = """\
* LM393 voltage comparator macro-model (one comparator per .SUBCKT LM393).
*
* NOT stored in the repository: downloaded by `python tasks.py models`
* (eda_agent/sim/fetch_models.py).
* Source: github.com/semianalog/mod12003, sim/LM393.sub,
* commit b4d5ec95502d7fd4714e8a1b6d88427f43a8ef9e (SHA-256 of the download is checked).
* The text is the classic "PARTS version 4.03" macro-model of 1990 for the
* National Semiconductor / TI LM393. The file carries no license text; redistribution
* is not confirmed (review-queue D26, D42), so the repository does not ship it.
*
* Changes: Ctrl-Z at the end removed, line ends normalized; the model text is unchanged.
* The wrapper LM393_DUAL at the end is written by this repository.
*
"""

LM393_FOOTER = """\
*
* [eda_agent] Two comparators in one package. Port names follow the package pins of the
* KiCad symbol: 1 OUT1, 2 IN1-, 3 IN1+, 4 GND, 5 IN2+, 6 IN2-, 7 OUT2, 8 VCC.
* The outputs are open collector: they need a pull-up resistor in the circuit.
.SUBCKT LM393_DUAL OUT1 IN1N IN1P GND IN2P IN2N OUT2 VCC
XA IN1P IN1N VCC GND OUT1 LM393
XB IN2P IN2N VCC GND OUT2 LM393
.ENDS
"""

DOWNLOADS = (
    Download(
        name="lm393.lib",
        url="https://raw.githubusercontent.com/semianalog/mod12003/"
        "b4d5ec95502d7fd4714e8a1b6d88427f43a8ef9e/sim/LM393.sub",
        sha256="8654787cc3310c3923086b7f528133ef3beb5e8a947464c4efa8e7e9bfc9a17e",
        header=LM393_HEADER,
        footer=LM393_FOOTER,
    ),
)


def downloaded_model(name: str) -> Path:
    """models/ 下要下载才有的模型文件的路径（不保证存在）。"""
    return MODELS_DIR / name


def assemble(item: Download, raw: bytes) -> str:
    digest = hashlib.sha256(raw).hexdigest()
    if digest != item.sha256:
        raise ValueError(f"{item.url} 的 SHA-256 是 {digest}，应为 {item.sha256}")
    text = raw.decode("ascii").replace("\r\n", "\n").rstrip("\x1a").rstrip("\n") + "\n"
    return item.header + text + item.footer


def fetch(item: Download, directory: Path = MODELS_DIR, timeout_s: float = 60) -> Path:
    with urllib.request.urlopen(item.url, timeout=timeout_s) as response:
        raw = response.read()
    target = directory / item.name
    target.write_text(assemble(item, raw), encoding="ascii", newline="\n")
    return target


def main() -> int:
    for item in DOWNLOADS:
        target = MODELS_DIR / item.name
        if target.exists():
            print("已有", target)
            continue
        print("下载", item.url)
        print("写出", fetch(item))
    return 0


if __name__ == "__main__":
    sys.exit(main())

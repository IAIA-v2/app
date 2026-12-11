#!/usr/bin/env python3
from setuptools import setup

PLUGIN_ENTRY_POINT = "ovos-skill-iaia-bustia.iaia=ovos_skill_iaia_bustia:IaiaBustiaSkill"

setup(
    name="ovos-skill-iaia-bustia",
    version="0.1.0",
    description="IAIA: personal voice mailbox (pending voice messages and real reminders)",
    packages=["ovos_skill_iaia_bustia"],
    package_data={"ovos_skill_iaia_bustia": ["locale/*/*/*"]},
    install_requires=[],
    entry_points={"ovos.plugin.skill": PLUGIN_ENTRY_POINT},
)

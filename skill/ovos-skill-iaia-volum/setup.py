#!/usr/bin/env python3
from setuptools import setup

PLUGIN_ENTRY_POINT = "ovos-skill-iaia-volum.iaia=ovos_skill_iaia_volum:IaiaVolumSkill"

setup(
    name="ovos-skill-iaia-volum",
    version="0.1.0",
    description="Iaia: volum general (un sol valor, 0-100 %) per veu; sincronitzat amb l'app via iaia-bridge",
    packages=["ovos_skill_iaia_volum"],
    package_data={"ovos_skill_iaia_volum": ["locale/*/*/*"]},
    install_requires=[],
    entry_points={"ovos.plugin.skill": PLUGIN_ENTRY_POINT},
)

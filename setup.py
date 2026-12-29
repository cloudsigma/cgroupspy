#!/usr/bin/env python

import os
import re
from setuptools import setup

ROOT = os.path.dirname(os.path.abspath(__file__))

with open(os.path.join(ROOT, 'cgroupspy', '__init__.py')) as file:
    version = re.search(r'^__version__ = "([^"]+)"', file.read(), re.MULTILINE).group(1)

try:
    with open(os.path.join(ROOT, 'README.md')) as file:
        long_description = file.read()
except IOError:
    long_description = ""

setup(
    name='cgroupspy',
    version=version,
    packages=['cgroupspy'],
    package_data={'cgroupspy': ['*.pyi', 'py.typed']},
    data_files=[('share/cgroupspy/dashboards', ['dashboards/cgroupspy.json'])],
    entry_points={
        'console_scripts': [
            'cgroupspy=cgroupspy.cli:main',
            'cgroupspy-exporter=cgroupspy.exporters:main',
        ],
    },
    extras_require={
        'prometheus': ['prometheus-client>=0.20,<1'],
        'opentelemetry': ['opentelemetry-api>=1.20,<2'],
        'exporters': [
            'prometheus-client>=0.20,<1',
            'opentelemetry-api>=1.20,<2',
        ],
        # Current libvirt-python releases are source distributions and require
        # Python 3.9+; older interpreters should use their host binding.
        'libvirt': ['libvirt-python>=12.10,<13; python_version >= "3.9"'],
    },
    project_urls={
        'Documentation': 'https://github.com/cloudsigma/cgroupspy/tree/master/docs',
        'Changelog': 'https://github.com/cloudsigma/cgroupspy/blob/master/CHANGELOG.md',
        'Issues': 'https://github.com/cloudsigma/cgroupspy/issues',
    },
    author='CloudSigma AG',
    author_email='dev-support@cloudsigma.com',
    maintainer='Miguel Trujillo',
    maintainer_email='miguel@cloudsigma.com',
    url='https://github.com/cloudsigma/cgroupspy',
    keywords=[
        'cgroups',
        'linux',
        'virtual-machines',
    ],
    classifiers=[
        'Programming Language :: Python :: 2.7',
        'Programming Language :: Python :: 3',
        'Programming Language :: Python :: 3.6',
        'Programming Language :: Python :: 3.7',
        'Programming Language :: Python :: 3.8',
        'Programming Language :: Python :: 3.9',
        'Programming Language :: Python :: 3.10',
        'Programming Language :: Python :: 3.11',
        'Programming Language :: Python :: 3.12',
        'Programming Language :: Python :: 3.13',
        'Programming Language :: Python :: 3.14',
        'Programming Language :: Python :: 3.15',
        'Operating System :: POSIX :: Linux',
        "Development Status :: 5 - Production/Stable",
        "Intended Audience :: System Administrators",
        "Intended Audience :: Developers",
        "License :: OSI Approved :: BSD License"
    ],
    license='New BSD',
    description="Read-only VM-aware Linux cgroup inventory and resource observations, with explicit control APIs",
    long_description=long_description,
    long_description_content_type='text/markdown',
    python_requires=">=2.7, !=3.0.*, !=3.1.*, !=3.2.*, !=3.3.*, !=3.4.*, !=3.5.*",
)

from setuptools import find_packages, setup

package_name = "fairino_fws_bridge"

setup(
    name=package_name,
    version="0.1.0",
    packages=find_packages(exclude=["test"]),
    data_files=[
        ("share/ament_index/resource_index/packages",
         ["resource/" + package_name]),
        ("share/" + package_name, ["package.xml"]),
        ("share/" + package_name + "/launch", ["launch/bridge.launch.py"]),
    ],
    install_requires=["setuptools"],
    zip_safe=True,
    maintainer="Meraj Safari",
    maintainer_email="59417175+ichbinmeraj@users.noreply.github.com",
    description="Read-only ROS 2 bridge for an FWS gateway.",
    license="Apache-2.0",
    entry_points={
        "console_scripts": [
            "bridge = fairino_fws_bridge.node:main",
        ],
    },
)

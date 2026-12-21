**[v27-rc1 • установка, быстрые обновления и тест AUX](V27.md)** — ниже описание v26.

# OSEE <> Hollyland Tally Bridge (Mikrotik Edition)

A lightweight bridge running on Mikrotik (Docker) to synchronize Tally lights between **OSEE GoStream** switchers and **Hollyland Wireless Tally** systems.

![Version](https://img.shields.io/badge/version-v26-green)
![Platform](https://img.shields.io/badge/platform-Mikrotik%20arm64-blue)

## Features
* **Zero-Config:** Automatically detects OSEE GoStream IP on the network.
* **Smart Emulator:** Emulates vMix API protocols (v27) required by Hollyland.
* **Dual Mode:**
    * **Bridge Mode:** Connects OSEE directly to Hollyland.
    * **Proxy Mode:** Sniffs traffic from a real vMix instance for debugging.
* **Low Latency:** 40ms polling interval.
* **Web Interface:** Status monitoring and configuration at `http://<CONTAINER_IP>:9090`.

## Installation
Please refer to [TallyBridge_Manual.html](TallyBridge_Manual.html) included in this repository for a step-by-step guide on setting up the Mikrotik router and container.

## Quick Update (Mikrotik Terminal)
1. Upload `tally-bridge.tar` to your router.
2. Run the update script provided in the manual.

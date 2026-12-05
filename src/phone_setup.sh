#!/data/data/com.termux/files/usr/bin/bash
# tracker phone setup (run inside Termux on the phone, once).
# Copy these 4 files from the PC's tracker folder into one folder on the phone first:
#     collector.py  sync.py  housekeeping.py  phone_setup.sh
# then in Termux:   termux-setup-storage      (allow access when Android asks)
#                   bash ~/storage/downloads/tracker_phone/phone_setup.sh
set -e
SRC="$(cd "$(dirname "$0")" && pwd)"

echo "== installing python and libraries"
pkg install -y python
pip install requests beautifulsoup4

echo "== copying tracker into ~/tracker"
mkdir -p ~/tracker
cp "$SRC/collector.py" "$SRC/sync.py" "$SRC/housekeeping.py" ~/tracker/

# start script: keeps the CPU awake (wake lock) and starts the loop in phone mode
cat > ~/tracker/start.sh <<'X'
#!/data/data/com.termux/files/usr/bin/sh
termux-wake-lock
cd ~/tracker
nohup python collector.py --loop 300 --role phone >/dev/null 2>&1 &
X
cat > ~/tracker/stop.sh <<'X'
#!/data/data/com.termux/files/usr/bin/sh
pkill -f "collector.py --loop" && echo "stopped" || echo "wasn't running"
termux-wake-unlock
X
cat > ~/tracker/status.sh <<'X'
#!/data/data/com.termux/files/usr/bin/sh
pgrep -f "collector.py --loop" >/dev/null && echo "collector: RUNNING" || echo "collector: STOPPED"
tail -n 8 ~/tracker/data/collector.log 2>/dev/null
X
chmod +x ~/tracker/*.sh

# Termux:Boot runs everything in ~/.termux/boot/ when the phone starts
mkdir -p ~/.termux/boot
cp ~/tracker/start.sh ~/.termux/boot/start-tracker
chmod +x ~/.termux/boot/start-tracker

echo "== starting"
sh ~/tracker/stop.sh >/dev/null 2>&1 || true
sh ~/tracker/start.sh
sleep 20
sh ~/tracker/status.sh
echo
echo "Done. Commands from now on:  sh ~/tracker/status.sh   sh ~/tracker/stop.sh   sh ~/tracker/start.sh"

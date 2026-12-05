#!/bin/bash

# Name: restart_demo.sh
# Purpose: Kill and restart the "solis_dal_ai_demo.py" streamlit app

echo "Searching for streamlit processes running solis_dal_ai_demo.py..."
PIDS=$(ps -ef | grep "[s]treamlit run solis_dal_ai_demo.py" | awk '{print $2}')

if [ -z "$PIDS" ]; then
  echo "No existing solis_dal_ai_demo.py processes found."
else
  echo "Killing the following PIDs: $PIDS"
  kill -9 $PIDS
  echo "Killed them. Waiting briefly..."
  sleep 2
fi

# Create log directories if they don't exist
mkdir -p logs

# Get current timestamp for log rotation
TIMESTAMP=$(date +"%Y%m%d_%H%M%S")

# Archive previous log if it exists
if [ -f logs/solis_dal_ai_demo.log ]; then
  mv logs/solis_dal_ai_demo.log logs/solis_dal_ai_demo_${TIMESTAMP}.log
fi

echo "Starting new solis_dal_ai_demo.py streamlit in the background..."
nohup streamlit run solis_dal_ai_demo.py > logs/solis_dal_ai_demo.log 2>&1 &
echo "Done! Check logs/solis_ai_studio.log for output and logs/debug.log for application logs."

# Tail the log file to show initial startup
echo "Showing initial log output:"
tail -f logs/solis_dal_ai_demo.log | head -n 20

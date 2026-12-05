#!/bin/bash

# Name: restart_solis_dal_ai_api.sh
# Purpose: Kill and restart the "solis_dal_ai_api.py" FastAPI service

echo "Searching for FastAPI/uvicorn processes..."
PIDS=$(ps -ef | grep "[u]vicorn\|[s]olis_dal_ai_api.py" | awk '{print $2}')

if [ -z "$PIDS" ]; then
  echo "No existing FastAPI/uvicorn processes found."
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
if [ -f logs/solis_dal_ai_api.log ]; then
  mv logs/solis_dal_ai_api.log logs/solis_dal_ai_api_${TIMESTAMP}.log
fi

echo "Starting FastAPI service with uvicorn in the background..."
# Notice the change here - using uvicorn with explicit host and port
nohup uvicorn solis_dal_ai_api:app --host 0.0.0.0 --port 8000 --log-level info > data/logs/solis_dal_ai_api.log 2>&1 &
NEW_PID=$!
echo "Started with PID: $NEW_PID"

echo "Done! Check data/logs/solis_dal_ai_api.log for output."
echo "Displaying the first 20 lines of the log:"
sleep 2
tail -f data/logs/solis_dal_ai_api.log | head -n 20

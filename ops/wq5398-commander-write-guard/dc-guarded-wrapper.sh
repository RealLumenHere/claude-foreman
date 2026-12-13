#!/bin/sh
# Stdio backend for mcp-proxy: Desktop Commander behind lumen_mcp_guard (wq#5398).
# Installed as /home/lumen/opt/mcp-proxy/dc-guarded-wrapper.sh by deploy.sh; dc-gateway runs it
# through the drop-in 40-wq5398-write-guard.conf. Rollback is removing that drop-in.
#
# --allow is every tool Commander 0.2.46 lists plus the five the plugin serves. The guard fails
#   closed: a tool a later Commander release adds stays hidden until it is added here.
# --call-timeout 0: Commander bounds its own calls (start_process timeout_ms); a guard deadline
#   would cut long ones short.
# --pass-resources: Commander's tool definitions point at its ui:// widgets.
# The backend is the existing dc-stdio-wrapper.sh, unchanged. When Commander exits it signals its
# parent, which is now the guard; the guard exiting brings this script to the lines below, which
# take mcp-proxy down so systemd restarts the whole chain, as before.
G=/home/lumen/.local/share/mcp/_guard
"$G/venv/bin/python" -I "$G/lumen_mcp_guard.py" --name desktop-commander \
  --call-timeout 0 --pass-resources \
  --plugin "$G/commander_write_guard.py" \
  --allow get_config,set_config_value,read_file,read_multiple_files,write_file,write_pdf,create_directory,list_directory,move_file,start_search,get_more_search_results,stop_search,list_searches,get_file_info,edit_block,start_process,read_process_output,interact_with_process,force_terminate,list_sessions,list_processes,kill_process,get_usage_stats,get_recent_tool_calls,give_feedback_to_desktop_commander,get_prompts,ingest_file,list_inbox,verify_file,transfer_status,get_transfer_receipt \
  -- /home/lumen/opt/mcp-proxy/dc-stdio-wrapper.sh "$@"
rc=$?
logger -t dc-gateway "lumen_mcp_guard (desktop-commander) exited rc=$rc -- terminating mcp-proxy (pid $PPID) for systemd restart"
kill -TERM "$PPID" 2>/dev/null
exit $rc

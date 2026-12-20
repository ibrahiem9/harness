#!/usr/bin/env bash
# Record only the exact child session launched by harness chat.
if [[ -n "${HARNESS_CHAT_RUN:-}" && -n "${HARNESS_CHAT_CLI:-}" ]]; then
  exec "${HARNESS_PYTHON:-python3}" -m harness_cli.chat --record-native-hook "$HARNESS_CHAT_CLI" "$HARNESS_CHAT_RUN"
fi

# R20: one pinned hook missing from the initial HTML
sed -i 's/data-testid="send-btn"/data-testid="send-button"/' /app/static/index.html && ! grep -q 'data-testid="send-btn"' /app/static/index.html

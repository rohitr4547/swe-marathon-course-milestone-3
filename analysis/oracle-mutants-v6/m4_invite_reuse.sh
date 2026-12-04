# R17: an accepted invitation is never used up
sed -i "s/c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(code,))/pass/" /app/server.py && ! grep -q "SET uses=uses+1" /app/server.py

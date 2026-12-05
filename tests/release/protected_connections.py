"""AC-24. Exercise real TLS, a signed private profile, and disposable SQL roles."""
from contextlib import closing
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
from threading import Thread
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'tests/assessment'))
from live_credit import ODS, connect, rows, server, setup
from admin_console import make_server
from borrower_intake import make_borrower_handler
from live_quarterly import denied


def role_checks(sock, root):
    # Only fictional aggregate projections are available to these local demo roles.
    views = ('QuarterlyActivation', 'QuarterlyRepayment', 'v_request_funding_progress')
    for index, view in enumerate(views):
        role, user = f"'demo_report_role_{index}'@'localhost'", f'demo_reader_{index}'
        account = f"'{user}'@'localhost'"
        rows(root, f'CREATE ROLE {role}')
        rows(root, f'CREATE USER {account}')
        rows(root, f'GRANT SELECT ON {ODS}.{view} TO {role}')
        rows(root, f'GRANT {role} TO {account}')
        rows(root, f'SET DEFAULT ROLE {role} TO {account}')
        with closing(connect(sock,user,ODS)) as reader:
            assert rows(reader,'SELECT CURRENT_ROLE()') == ((f"`demo_report_role_{index}`@`localhost`",),)
            assert rows(reader,f'SELECT COUNT(*) FROM {view}')[0][0] > 0
            denied(reader, 'SELECT PrivateEmailCipher FROM `User`')
            denied(reader, 'UPDATE Loan SET LoanState=LoanState WHERE 1=0')
    # A temporary direct evaluator grant isolates a single report for inspection.
    rows(root, "CREATE USER 'demo_evaluator'@'localhost'")
    grant = f'SELECT ON {ODS}.QuarterlyActivation'
    rows(root, f"GRANT {grant} TO 'demo_evaluator'@'localhost'")
    with closing(connect(sock,'demo_evaluator',ODS)) as evaluator:
        assert rows(evaluator,'SELECT COUNT(*) FROM QuarterlyActivation')[0][0] > 0
        denied(evaluator, 'SELECT * FROM BorrowerProfile')
        rows(root, f"REVOKE {grant} FROM 'demo_evaluator'@'localhost'")
        denied(evaluator, 'SELECT * FROM QuarterlyActivation')
    print('PASS three MySQL roles, three scoped users and three views; temporary evaluator view grant revoked')


def tls_profile(directory, root, env):
    cert, key = directory/'localhost.crt', directory/'localhost.key'
    config = directory/'tls.cnf'
    config.write_text('[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=ext\n'
                      '[dn]\nCN=localhost\n[ext]\nsubjectAltName=IP:127.0.0.1\n')
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1',
                    '-config',str(config),'-keyout',str(key),'-out',str(cert)],
                   check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cert,key)
    env.update(json.loads((directory/'delegation-env.json').read_text()))
    with patch.dict(os.environ,{**env,'ENTITLEMENTS_SECURE_COOKIE':'1'}):
        handler, _ = make_borrower_handler(env['LENDING_INTAKE_KEYRING'])
        with make_server(0,borrower_handler=handler) as app:
            app.socket = tls.wrap_socket(app.socket,server_side=True)
            thread = Thread(target=app.serve_forever,daemon=True)
            thread.start()
            try:
                with closing(HTTPSConnection('127.0.0.1',app.server_port,timeout=15,
                             context=ssl.create_default_context(cafile=str(cert)))) as client:
                    client.connect()
                    protocol = client.sock.version()
                    headers = {'Content-Type':'application/json'}
                    def request(method,path,data=None):
                        client.request(method,path,json.dumps(data) if data is not None else None,headers)
                        response = client.getresponse()
                        body = json.loads(response.read())
                        assert response.status == 200, (path,response.status)
                        return response, body
                    response, session = request('POST','/login',{'login':'active-pair','password':'Fictional test password'})
                    cookie = response.getheader('Set-Cookie')
                    assert '; Secure' in cookie
                    headers.update({'Cookie':cookie.split(';')[0],'X-CSRF-Token':session['csrf']})
                    inputs = {'monthlyIncome':'1234.56','externalObligations':'123.45'}
                    request('POST','/borrower/profile',{**inputs,'expectedVersion':None})
                    _, workspace = request('GET','/borrower/workspace')
                    assert all(workspace['profile'][k] == v for k,v in inputs.items())
                    encrypted, = rows(root, 'SELECT MonthlyIncomeCipher,ExternalObligationsCipher FROM BorrowerProfile WHERE UserID=72')
                    assert all(len(value) > 28 and amount.encode() not in value for amount,value in zip(inputs.values(),encrypted))
                    print(f'PASS {protocol} verified local certificate and secure session; signed profile write, owner read and encrypted MySQL values')
            finally:
                app.shutdown()
                thread.join()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='ac24-',dir='/tmp') as temp:
        directory = Path(temp)
        with server(directory) as (sock, mysql), closing(connect(sock)) as root:
            _, env = setup(directory,sock,mysql,root)
            role_checks(sock,root)
            tls_profile(directory,root,env)


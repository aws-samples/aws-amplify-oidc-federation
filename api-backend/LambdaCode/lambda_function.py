import cognitojwt
from cognitojwt.exceptions import CognitoJWTException
from jose.exceptions import JWTError
import boto3
from dynamodb_json import json_util
import os
from os import path
import datetime
import re
if path.exists('./jwks.json'):
    os.environ['AWS_COGNITO_JWSK_PATH'] = './jwks.json'

REGION = os.environ['COGNITO_REGION']
USERPOOL_ID = os.environ['USERPOOL_ID']
APP_CLIENT_ID = os.environ['APP_CLIENT_ID']
DDB_USAGE_TABLE = os.environ['DDB_USAGE_TABLE']
DDB_ROLES_TABLE = os.environ['DDB_ROLES_TABLE']
DEFAULT_CALL_LIMIT = os.environ['DEFAULT_CALL_LIMIT']
ROLE_ATTRIBUTE = os.environ['ROLE_ATTRIBUTE']
USERNAME = os.environ['USERNAME']
IDP_NAME = os.environ['IDP_NAME']
ddb = None
time = datetime.time(23, 59)
reset_date = str(int(datetime.datetime.combine(datetime.date.today(), time).timestamp()))

def on_lambda_load():
    global ddb
    ddb = boto3.client('dynamodb')


def lambda_handler(event, context):
    id_token = event['authorizationToken']
    methodArn = event['methodArn']
    path = returnPath(methodArn)

    try:
        verified_claims: dict = cognitojwt.decode(
            id_token,
            REGION,
            USERPOOL_ID,
            app_client_id=APP_CLIENT_ID,
            testmode=False  # Disable token expiration check for testing purposes
        )

        # Accept ID tokens only, and only for users who signed in through the
        # configured OIDC IdP. The role attribute is trusted because that IdP sets
        # it at each sign-in and users cannot write it (see the user pool client).
        if verified_claims.get('token_use') != 'id':
            return deniedResponse('null', 'Deny', methodArn, 'An ID token is required')
        if not isFederatedThroughIdp(verified_claims):
            return deniedResponse('null', 'Deny', methodArn, 'The user did not sign in through the configured identity provider')
        username = verified_claims.get(USERNAME)
        role = verified_claims.get(ROLE_ATTRIBUTE)
        if not username or not role:
            return deniedResponse('null', 'Deny', methodArn, 'The token has no username or role')
        response = ddb.get_item(TableName=DDB_USAGE_TABLE, Key={'PrincipalId': {'S': username}})

        if 'Item' not in response:
            ddb.put_item(
                TableName=DDB_USAGE_TABLE,
                Item={'PrincipalId': {'S': username}, 'CallLimit': {'N': DEFAULT_CALL_LIMIT},
                     'Calls': {'N': '1'}, 'TTL': {'N': reset_date}}
                )
        elif int(response['Item']['CallLimit']['N']) > int(response['Item']['Calls']['N']):
            Calls = str(int(response['Item']['Calls']['N']) + 1)
            ddb.update_item(
                TableName=DDB_USAGE_TABLE,
                Key={'PrincipalId': {'S': username}},
                AttributeUpdates={'Calls': {'Value': {'N': Calls}}}
                )
        else:
            errorMsg = "Daily call limit of {} has exceeded for {}".format(response['Item']['CallLimit']['N'], username)
            return deniedResponse(username, 'Deny', methodArn, errorMsg)
        return checkRolePermissions(role, path, ddb, DDB_ROLES_TABLE, username, methodArn)
    except CognitoJWTException as e:
        return deniedResponse('null', 'Deny', methodArn, str(e))
    except JWTError as e:
        return deniedResponse('null', 'Deny', methodArn, str(e))


def isFederatedThroughIdp(claims):
    identities = claims.get('identities')
    if not isinstance(identities, list):
        return False
    return any(isinstance(i, dict) and i.get('providerName') == IDP_NAME for i in identities)


def allowedResponse(principalId, effect, methodArn):
    policyDocument = generatePolicyDocument(effect, methodArn)
    policy = {
        'principalId': principalId,
        'policyDocument': policyDocument
    }
    return policy


def deniedResponse(principalId, effect, methodArn, error):
    policyDocument = generatePolicyDocument(effect, methodArn)
    policy = {
        'principalId': principalId,
        'policyDocument': policyDocument,
        'context': {
            'errorMessage': error
        }
    }
    return policy


def generatePolicyDocument(effect, methodArn):
    policyDocument = {
                    'Version': "2012-10-17",
                    'Statement': [
                        {
                            'Action': 'execute-api:Invoke',
                            'Resource': [
                                methodArn
                                ],
                            'Effect': effect
                        }
                    ]
                }
    return policyDocument


def returnPath(methodArn):
    delimiters = "/GET", "/POST", "/OPTIONS", "/HEAD", "/PUT", "/DELETE", "/PATCH", "/ANY", "?"
    regexPattern = '|'.join(map(re.escape, delimiters))
    return re.split(regexPattern, methodArn)[1]


def checkRolePermissions(role, path, ddb, DDB_ROLES_TABLE, principalId, methodArn):
    item = ddb.get_item(TableName=DDB_ROLES_TABLE, Key={'Resource': {'S': path}}).get('Item')
    roles = json_util.loads(item['Roles']['L']) if item and 'Roles' in item else []
    if role in roles:
        return allowedResponse(principalId, 'Allow', methodArn)
    else:
        error = "{} doesn't have a role attached which is allowed to access the resource: {} ".format(principalId, path)
        return deniedResponse(principalId, 'Deny', methodArn, error)


on_lambda_load()

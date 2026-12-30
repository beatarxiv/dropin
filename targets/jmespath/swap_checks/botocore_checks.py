"""Run the parts of botocore that call jmespath, on stubbed AWS responses.

Usage: botocore_checks.py paginator|waiter|endpoint

Nothing here uses the network.  botocore's own Stubber answers every call, the
credentials are made up, the caller's AWS settings are ignored, and an audit
hook stops and reports any attempt to connect.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from botocore.exceptions import WaiterError
from botocore.session import Session
from botocore.stub import Stubber

NETWORK_EVENTS = frozenset({
    'socket.connect', 'socket.getaddrinfo', 'socket.gethostbyaddr',
    'socket.gethostbyname', 'socket.sendmsg', 'socket.sendto',
})
ACCOUNT = '111122223333'
TABLE_ARN = f'arn:aws:dynamodb:us-east-1:{ACCOUNT}:table/books'

network_attempts: list[str] = []


def refuse_network(event: str, args: tuple[Any, ...]) -> None:
    if event in NETWORK_EVENTS:
        network_attempts.append(event)
        raise RuntimeError(f'{event}: these checks must stay offline')


def expect(what: str, actual: Any, wanted: Any) -> None:
    if actual != wanted:
        raise SystemExit(f'{what}: got {actual!r}, wanted {wanted!r}')


def new_client(service: str) -> Any:
    return Session().create_client(
        service, region_name='us-east-1',
        aws_access_key_id='made-up', aws_secret_access_key='made-up')


def check_paginator() -> None:
    client = new_client('s3')
    bucket = {'Bucket': 'shelf'}

    with Stubber(client) as stub:
        def two_pages(operation: str, token_name: str, token: str,
                      **extra: str) -> Any:
            stub.add_response(operation, {
                'Contents': [{'Key': 'a', 'Size': 1},
                             {'Key': 'b', 'Size': 20}],
                'IsTruncated': True, **extra}, bucket)
            stub.add_response(operation, {
                'Contents': [{'Key': 'c', 'Size': 30}],
                'IsTruncated': False}, {**bucket, token_name: token})
            return client.get_paginator(operation).paginate(**bucket)

        # result_key 'Contents', more_results 'IsTruncated',
        # output_token 'NextContinuationToken'.  botocore joins the pages by
        # extending the first page's list, which it reaches through a search,
        # so this also needs results to be the caller's data and not a copy.
        pages = two_pages('list_objects_v2', 'ContinuationToken', 'page-2',
                          NextContinuationToken='page-2')
        contents = pages.build_full_result()['Contents']
        expect('all pages joined',
               [entry['Key'] for entry in contents], ['a', 'b', 'c'])

        # An expression supplied by the caller, run on each page.
        pages = two_pages('list_objects_v2', 'ContinuationToken', 'page-2',
                          NextContinuationToken='page-2')
        expect('search across pages',
               list(pages.search('Contents[?Size > `10`].Key')), ['b', 'c'])

        # output_token 'NextMarker || Contents[-1].Key'
        pages = two_pages('list_objects', 'Marker', 'b')
        expect('last key used as the marker',
               list(pages.search('Contents[].Key')), ['a', 'b', 'c'])
        stub.assert_no_pending_responses()


def check_waiter() -> None:
    config = {'Delay': 0, 'MaxAttempts': 3}

    # Acceptors 'Reservations[].Instances[].State.Name'
    client = new_client('ec2')
    instance = {'InstanceIds': ['i-00000000000000000']}
    waiter = client.get_waiter('instance_running')
    with Stubber(client) as stub:
        def add_state(name: str) -> None:
            stub.add_response('describe_instances', {'Reservations': [
                {'Instances': [{'State': {'Name': name}}]}]}, instance)

        add_state('pending')
        add_state('running')
        waiter.wait(**instance, WaiterConfig=config)
        stub.assert_no_pending_responses()

        add_state('terminated')
        try:
            waiter.wait(**instance, WaiterConfig=config)
        except WaiterError as error:
            state = (error.last_response['Reservations'][0]['Instances'][0]
                     ['State']['Name'])
            expect('state that stopped the waiter', state, 'terminated')
        else:
            raise SystemExit('the waiter accepted a terminated instance')

    # Acceptor 'length(services[?!(length(deployments) == `1` &&
    #           runningCount == desiredCount)]) == `0`'
    client = new_client('ecs')
    service = {'cluster': 'default', 'services': ['web']}
    with Stubber(client) as stub:
        for running in (1, 2):
            stub.add_response('describe_services', {'services': [{
                'status': 'ACTIVE', 'deployments': [{'id': 'd-1'}],
                'runningCount': running, 'desiredCount': 2}]}, service)
        client.get_waiter('services_stable').wait(
            **service, WaiterConfig=config)
        stub.assert_no_pending_responses()


def check_endpoint() -> None:
    client = new_client('dynamodb')
    hosts: list[str | None] = []

    def record_host(params: dict[str, Any], **kwargs: Any) -> None:
        hosts.append(urlsplit(params['url']).hostname)

    # First in line, because the stubber's own handler ends the event.
    client.meta.events.register_first('before-call.*.*', record_host)
    item = {'title': {'S': 'Emma'}}
    with Stubber(client) as stub:
        for table in (TABLE_ARN, 'books'):
            # ResourceArnList is 'keys(RequestItems)'
            stub.add_response('batch_get_item', {})
            client.batch_get_item(RequestItems={table: {'Keys': [item]}})
            # ResourceArnList is 'TransactItems[*].[ConditionCheck.TableName,
            # Put.TableName, Delete.TableName, Update.TableName][]'
            stub.add_response('transact_write_items', {})
            client.transact_write_items(
                TransactItems=[{'Put': {'TableName': table, 'Item': item}}])

    # The account number can only come from the table ARN in the request.
    of_account = f'{ACCOUNT}.ddb.us-east-1.amazonaws.com'
    regional = 'dynamodb.us-east-1.amazonaws.com'
    expect('request hosts', hosts,
           [of_account, of_account, regional, regional])


CHECKS: dict[str, Callable[[], None]] = {
    'paginator': check_paginator,
    'waiter': check_waiter,
    'endpoint': check_endpoint,
}


def main(arguments: list[str]) -> None:
    if len(arguments) != 1 or arguments[0] not in CHECKS:
        raise SystemExit(f'usage: botocore_checks.py {"|".join(CHECKS)}')
    for name in [name for name in os.environ if name.startswith('AWS_')]:
        del os.environ[name]
    os.environ['AWS_CONFIG_FILE'] = os.devnull
    os.environ['AWS_SHARED_CREDENTIALS_FILE'] = os.devnull
    sys.addaudithook(refuse_network)
    CHECKS[arguments[0]]()
    expect('network attempts', network_attempts, [])
    print(f'{arguments[0]}: ok')


if __name__ == '__main__':
    main(sys.argv[1:])

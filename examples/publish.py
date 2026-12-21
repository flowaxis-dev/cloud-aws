from lambda_mock import Binding, MockPublisher

target = Binding("222222222222", "us-east-1", "example-publish", "example-artifacts", "42/prod")
publisher = MockPublisher(target)
receipt = publisher.publish(target, (target.account, target.role), b"synthetic artifact")
print(receipt.checksum)

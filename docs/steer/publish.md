# State a preference

**Reader:** someone who holds alpha. **Questions:** how do I say which domains matter to me, when does it count, and how do I check it? **Owner:** Nomon maintainers. **Source:** `nomon/preferences.py`, `spec/steering.py`. **Review:** 2027-01-17.

You put one text on the chain, signed with the coldkey that holds the stake. It moves no stake. It costs the fee of the network for one small transaction, which the command shows first, so the coldkey needs a little free TAO. [Steering explained](../concepts/steering.md) shows how much it can change.

## 1. Look before you sign

Without `--send` the command signs nothing. It prints the text, the network and the subnet for which it is good, your address, the fee, the last block at which it can come, and the season from which it counts.

<!-- not run: it needs a wallet with a coldkey. The tests of the signed text use made-up keys -->
```sh
uv run --locked nomon prefer native=600000 weights=400000 --network testnet --wallet my_stake
```

The numbers are parts per million. What you leave out gets 0, and what is missing to 1,000,000 follows the base weights.

## 2. Send

<!-- not run: it signs with a coldkey and pays a fee. The tests use made-up keys and a chain of their own -->
```sh
uv run --locked nomon prefer native=600000 weights=400000 --network testnet --wallet my_stake --send
```

The command shows the same again, asks for the password of your coldkey, and sends the text once, as a remark (`System.remark_with_event`). It ends when a final block shows the remark, and names that block. If the remark did not get on the chain, it says so and sends nothing again.

A new subnet reads preferences from one round before its first cutoff on. Nobody reads one that was sent earlier, so the command refuses to make it.

The text cannot be used for anything else: not for another subnet, not in a later season, and not twice.

## 3. Or send it with another program

Any wallet that can send `System.remark_with_event` will do. Step 1 prints the text and its bytes. Send exactly these.

The preference belongs to the account that the chain names as the sender of the remark. If a proxy sends it for you, that is your account. For a multisig it is the multisig.

## 4. Check it

`preferences.json` of a round holds every accepted text with its block and its sender. A refused one has a code that begins with `P_` ([what to do](../reference/errors.md)). The newest accepted text counts from the next season on.

To withdraw, send a text with 0 for every domain: `native=0`.

## What it does not do

It chooses no winner, no miner and no validator. It moves at most the part that the [limits](../concepts/steering.md#the-limits) allow. If you mine in the domain that you prefer, the round marks it.
